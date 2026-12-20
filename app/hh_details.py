import json
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

from bs4 import BeautifulSoup, NavigableString

from app.publications import publication_date
from app.sources import salary
from app.distance import point, km

MAX_PAGE_BYTES = 3_000_000


class HhDetailError(Exception):
    def __init__(self, status, message, retry_seconds=None):
        super().__init__(message)
        self.status = status
        self.retry_seconds = retry_seconds


def retry_after(header):
    if not header:
        return 900
    try:
        if header.isdecimal():
            return max(60, min(int(header), 86400))
        at = parsedate_to_datetime(header)
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        return max(60, min(int((at - datetime.now(UTC)).total_seconds()), 86400))
    except (TypeError, ValueError, OverflowError):
        return 900


def clean_html(value):
    soup = BeautifulSoup(value, "html.parser")
    for element in soup(["script", "style", "iframe", "template", "noscript", "svg"]):
        element.decompose()
    for element in soup(["p", "div", "br", "li", "h1", "h2", "h3", "h4"]):
        element.insert_before(NavigableString("\n"))
        element.insert_after(NavigableString("\n"))
        if element.name == "li":
            element.insert(0, NavigableString("• "))
    lines = (" ".join(line.split()) for line in soup.get_text().splitlines())
    return "\n".join(line for line in lines if line and line != "•")


def extract_format(soup):
    el = soup.select_one('[data-qa="vacancy-work-format"],[data-qa="work-formats"],'
                         '[data-qa="vacancy-view-work-formats"],[data-qa="vacancy-view-work-format"],'
                         '[data-qa="vacancy-work-formats"]')
    label = re.compile(r"^\s*формат работы\s*:?\s*",re.I)
    if not el:
        for node in soup.find_all(string=label):
            if node.find_parent(attrs={"data-qa":"vacancy-description"}):
                continue
            el = node.parent
            if not label.sub("",el.get_text(" ",strip=True)):
                el = el.parent
            break
    if el:
        value = label.sub("",el.get_text(" ",strip=True)).strip()
        if 0 < len(value) <= 150:
            return value[:1].upper()+value[1:]


def workplace(soup, locations, area):
    addresses = []
    for node in soup.select('[data-qa="vacancy-view-raw-address"],[data-qa="vacancy-address"],'
                            '[data-qa="vacancy-view-address"],[data-qa="vacancy-address-text"],'
                            '[itemprop="streetAddress"]'):
        raw = node.get_text(" ", strip=True)
        raw = re.sub(r"^(?:где предстоит работать|адрес работы|адрес)\s*:?\s*", "", raw, flags=re.I)
        if raw and raw.casefold() != (area or "").casefold() and raw.casefold() not in ("показать на карте","на карте"):
            addresses.append(raw)
    if not addresses:
        for loc in locations:
            address = loc.get("address") if isinstance(loc,dict) else None
            if isinstance(address,dict) and address.get("streetAddress"):
                street = str(address["streetAddress"]).strip()
                city = str(address.get("addressLocality") or "").strip()
                if street and street.casefold() != city.casefold():
                    addresses.append(f"{city}, {street}" if city and not street.startswith(city) else street)
    return " · ".join(dict.fromkeys(addresses))[:500]


def parse_page(html, external_id):
    soup = BeautifulSoup(html, "html.parser")
    def text_at(selector):
        element = soup.select_one(selector)
        return element.get_text(" ", strip=True) if element else ""

    entry = {}
    for tag in soup.select('script[type="application/ld+json"]', limit=12):
        try:
            candidate = json.loads(tag.string or "")
        except (ValueError, TypeError):
            continue
        if isinstance(candidate, dict) and candidate.get("@type") == "JobPosting":
            entry = candidate
            break

    identifier = entry.get("identifier")
    if isinstance(identifier, dict) and identifier.get("value"):
        if str(identifier["value"]) != external_id:
            raise HhDetailError("UNAVAILABLE", "HH вернул карточку с другим номером.")

    title = text_at('[data-qa="vacancy-title"]') or entry.get("title")
    block = soup.select_one('[data-qa="vacancy-description"]')
    details = clean_html(str(block)) if block else clean_html(entry.get("description") or "")
    if not title or len(details) < 40:
        heading = soup.title.get_text(" ", strip=True).casefold() if soup.title else ""
        if "капча" in heading or "captcha" in heading or soup.select_one('input[name="captcha"]'):
            raise HhDetailError("BLOCKED", "HH запросил проверку в браузере.", 3600)
        raise HhDetailError("UNAVAILABLE", "В публичной карточке HH нет доступного описания.")

    fields = {"title": str(title)[:500], "description": details[:40000]}
    company = entry.get("hiringOrganization")
    employer = text_at('[data-qa="vacancy-company-name"]') or (company.get("name") if isinstance(company, dict) else None)
    if employer:
        fields["employer_name"] = str(employer)[:500]
    location = entry.get("jobLocation")
    locations = location if isinstance(location, list) else [location]
    if isinstance(location, list):
        location = location[0] if len(location) == 1 else None
    if isinstance(location, dict) and isinstance(location.get("address"), dict):
        locality = location["address"].get("addressLocality")
        if locality:
            fields["area"] = str(locality)[:500]
        region = location["address"].get("addressRegion")
        if region:
            fields["area_region"] = str(region)[:500]
    if address := workplace(soup, locations, fields.get("area")):
        fields["work_address"] = address
    points = []
    for loc in locations:
        geo = loc.get("geo") if isinstance(loc,dict) else None
        if isinstance(geo,dict) and (coords := point(geo.get("latitude"),geo.get("longitude"))):
            points.append(coords)
    if points:
        fields["work_lat"], fields["work_lng"] = min(points,key=lambda p: km(*p))
    date = publication_date(entry.get("datePosted"))
    if date:
        fields["published_at"] = date
    if experience := text_at('[data-qa="vacancy-experience"]'):
        fields["experience"] = experience[:500]
    if work_format := extract_format(soup):
        fields["work_format"] = work_format[:500]
    elif entry.get("jobLocationType") == "TELECOMMUTE":
        fields["work_format"] = "Удалённая работа"
    pay = text_at('[data-qa="vacancy-salary"],[data-qa="vacancy-compensation"]')
    if pay:
        fields.update(salary(pay))
    skills = [elem.get_text(" ", strip=True)[:100] for elem in soup.select('[data-qa="skills-element"]', limit=50)]
    if skills:
        fields["skills"] = list(dict.fromkeys(value for value in skills if value))
    types = {"FULL_TIME":"Полная занятость","PART_TIME":"Частичная занятость","INTERN":"Стажировка",
             "TEMPORARY":"Временная работа","CONTRACTOR":"Договор"}
    employment = entry.get("employmentType") or []
    if isinstance(employment, str):
        employment = [employment]
    if isinstance(employment, list):
        labels = [types[item] for item in employment if isinstance(item, str) and item in types]
        if labels:
            fields["employment_type"] = ", ".join(dict.fromkeys(labels))
    offer = entry.get("baseSalary")
    if isinstance(offer, dict) and isinstance(offer.get("currency"), str):
        amount = offer.get("value")
        if not isinstance(amount, dict):
            amount = {"value": amount}
        unit = {"MONTH":"за месяц","YEAR":"за год","DAY":"за день","HOUR":"за час",
                "WEEK":"за неделю"}.get(str(amount.get("unitText")).upper())
        if "currency" not in fields:
            for source, dest in (("minValue","salary_from"),("maxValue","salary_to")):
                value = amount.get(source)
                if value is None and amount.get("minValue") is None and amount.get("maxValue") is None:
                    value = amount.get("value")
                if isinstance(value,str) and re.fullmatch(r"\d{1,12}",value):
                    value = int(value)
                if isinstance(value, (int,float)) and not isinstance(value,bool) and 0 < value < 10**12:
                    fields.setdefault(dest, int(value))
            if "salary_from" in fields or "salary_to" in fields:
                fields["currency"] = "RUB" if offer["currency"] == "RUR" else offer["currency"][:8]
        if unit and "currency" in fields:
            fields.setdefault("salary_period",unit)
    headings = {
        "обязанности": "responsibilities", "задачи": "responsibilities", "чем предстоит заниматься": "responsibilities",
        "требования": "requirements", "наши ожидания": "requirements", "условия": "conditions", "мы предлагаем": "conditions",
    }
    selected, blocks = None, {}
    for line in details.splitlines():
        label = line.casefold().strip(": .")
        if label in headings:
            selected = headings[label]
        elif selected and re.match(r"^(ключевые навыки|будет плюсом|о компании)\b", label):
            selected = None
        elif selected:
            blocks.setdefault(selected, []).append(line)
    fields.update({key: "\n".join(values)[:15000] for key, values in blocks.items()})
    return fields

