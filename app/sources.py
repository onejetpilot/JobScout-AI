import csv
import io
import re
from html import unescape
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from app.publications import publication_date

MAX_BYTES = 2_000_000
URL = re.compile(r"https?://[^\s<>\"'\[\]()]+", re.I)
DIRECT = re.compile(r"/vacancy/([0-9]{1,24})/?")
HOST = re.compile(r"(?:[a-z0-9-]+\.)?hh\.ru")


def canonical(raw):
    try:
        parsed = urlsplit(unescape(raw.strip()))
        match = DIRECT.fullmatch(parsed.path)
        if (parsed.scheme == "https" and HOST.fullmatch(parsed.netloc.lower())
                and match and int(match[1]) > 0):
            vacancy_id = str(int(match[1]))
            return vacancy_id, f"https://hh.ru/vacancy/{vacancy_id}"
    except ValueError:
        pass
    return None


def is_search_link(raw):
    try:
        link = urlsplit(raw)
        return bool(HOST.fullmatch(link.netloc.lower()) and link.path.rstrip("/") == "/search/vacancy")
    except ValueError:
        return False


def salary(value):
    value = " ".join(value.split())
    match = re.search(
        r"(?:(от|до)\s+)?(\d[\d ]*)(?:\s*(?:[–—-]|до)\s*(\d[\d ]*))?\s*(₽|руб\.?|RUB|USD|EUR|\$|€)",
        value, re.I,
    )
    if not match:
        return {}
    prefix, lower, upper, currency = match.groups()
    aliases = {"₽": "RUB", "РУБ": "RUB", "$": "USD", "€": "EUR"}
    if len("".join(lower.split())) > 12 or upper and len("".join(upper.split())) > 12:
        return {}
    amount = int("".join(lower.split()))
    data = {"currency": aliases.get(currency.upper().rstrip("."), currency.upper())}
    data["salary_to" if prefix and prefix.lower() == "до" else "salary_from"] = amount
    if upper:
        data["salary_to"] = int("".join(upper.split()))
    elif not prefix:
        data["salary_to"] = amount
    period = re.search(r"\b(?:за|в) (месяц|час|день|смену|неделю|год|проект|вахту)\b", value, re.I)
    if period:
        data["salary_period"] = "за " + period[1].lower()
    if re.search("до вычета", value, re.I):
        data["salary_gross"] = True
    elif re.search("на руки", value, re.I):
        data["salary_gross"] = False
    return data


def add_candidate(raw, fields, found, pending):
    result = canonical(raw)
    if result:
        vacancy_id, url = result
        card = found.setdefault(vacancy_id, {"external_id": vacancy_id, "canonical_url": url})
        for key, value in fields.items():
            if value is not None and value != "" and (key not in card or card[key] is None):
                card[key] = value
    elif re.search(r"(?:redirect|click|vacancy|hh\.ru)", raw, re.I):
        # Avoid persisting tracking query tokens.
        try:
            link = urlsplit(raw)
            if link.scheme in ("http", "https") and link.hostname and not (link.username or link.password):
                pending.add((link.scheme + "://" + link.hostname + link.path)[:500])
        except ValueError:
            pass


def employer_link(raw):
    try:
        link = urlsplit(raw)
        return (link.scheme == "https" and HOST.fullmatch(link.netloc.lower())
                and re.fullmatch(r"/employer/[0-9]+/?", link.path))
    except ValueError:
        return False


class ManualSource:
    capabilities = frozenset({"discover"})

    @staticmethod
    def healthcheck():
        return True

    @staticmethod
    def parse(value, html=False):
        found, pending = {}, set()
        if html:
            soup = BeautifulSoup(value, "html.parser")
            for el in soup(["script", "style", "iframe", "object", "template", "svg", "img"]):
                el.decompose()
            for anchor in soup.find_all("a", href=True, limit=1000):
                href = anchor["href"]
                fields = {}
                label = anchor.get_text(" ", strip=True)
                if label and not URL.match(label) and label.casefold() not in (
                    "открыть", "подробнее", "смотреть вакансию", "откликнуться",
                ):
                    fields["title"] = label[:500]
                if canonical(href):
                    for parent in list(anchor.parents)[:6]:
                        ids = {canonical(a["href"])[0] for a in parent.find_all("a", href=True)
                               if canonical(a["href"])}
                        if len(ids) != 1 or parent.name in ("html", "body", "[document]"):
                            break
                        for marker, field in (
                            ("employer", "employer_name"), ("area", "area"),
                            ("snippet", "snippet"), ("salary", "salary"), ("published_at", "published_at"),
                        ):
                            node = parent.select_one(f'[data-field="{marker}"]')
                            if node:
                                content = node.get_text(" ", strip=True)[:4000]
                                if field == "salary":
                                    fields.update(salary(content))
                                elif field == "published_at":
                                    fields[field] = publication_date(content)
                                else:
                                    fields[field] = content
                        if parent.name in ("tr", "article", "li") or parent.has_attr("data-vacancy"):
                            block = parent.get_text(" ", strip=True)[:4000]
                            if "currency" not in fields:
                                fields.update(salary(block))
                            if "employer_name" not in fields:
                                employer = next((item.get_text(" ", strip=True) for item in parent.find_all("a", href=True)
                                                 if employer_link(item["href"])), None)
                                if employer:
                                    fields["employer_name"] = employer[:500]
                            break
                add_candidate(href, fields, found, pending)
            value = soup.get_text("\n")
        for line in value.splitlines()[:5000]:
            for match in URL.finditer(line):
                fields = {}
                label = line[:match.start()].strip(" \t-–—:()")
                raw = match[0].rstrip(".,);]")
                if not html and canonical(raw) and label and len(label) <= 150:
                    # Plain-text titles are accepted only with an explicit label.
                    prefix, _, title = label.partition(":")
                    if prefix.casefold() in ("должность", "вакансия", "vacancy") and title.strip():
                        fields["title"] = title.strip()
                if len(found) < 1000:
                    add_candidate(raw, fields, found, pending)
        return list(found.values()), sorted(pending)

    @staticmethod
    def csv(raw):
        found, pending = {}, set()
        for count, card in enumerate(csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))):
            if count >= 1000:
                raise ValueError("В CSV допускается до 1000 строк.")
            fields = {k: card[k][:4000] for k in ("title", "employer_name", "area", "snippet", "description")
                      if card.get(k)}
            if card.get("salary"):
                fields.update(salary(card["salary"]))
            if published_at := publication_date(card.get("published_at")):
                fields["published_at"] = published_at
            add_candidate(card.get("url") or card.get("canonical_url") or "", fields, found, pending)
        return list(found.values()), sorted(pending)

