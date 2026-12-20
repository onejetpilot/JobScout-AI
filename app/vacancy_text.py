import re

from app.sources import ManualSource, URL, canonical, salary
from app.publications import publication_date

LABELS = {
    "адрес работы": "work_address", "где предстоит работать": "work_address",
    "название": "title", "должность": "title", "вакансия": "title",
    "компания": "employer_name", "работодатель": "employer_name",
    "город": "area", "регион": "area", "формат работы": "work_format",
    "опыт работы": "experience", "требуемый опыт": "experience",
}
META = re.compile(r"^(?:опыт работы|формат работы|график|занятость|рабочие часы|выплаты|оформление|навыки|описание)\b", re.I)
DESCRIPTION = re.compile(r"^(?:обязанности|требования|условия|о компании|о вакансии|описание вакансии|чем предстоит заниматься)\b", re.I)


def parse_vacancy_text(text, link=""):
    cards, pending = ManualSource.parse(text)
    explicit = canonical(link) if link.strip() else None
    if link.strip() and explicit is None:
        raise ValueError("invalid vacancy link")
    if explicit:
        external_id, url = explicit
    elif len(cards) == 1:
        external_id, url = cards[0]["external_id"], cards[0]["canonical_url"]
    else:
        raise ValueError("a single vacancy link is required")
    lines = [line.replace("\x00", "").strip() for line in text.splitlines()]
    lines = [line for line in lines if line and not URL.fullmatch(line)]
    if not lines:
        raise ValueError("vacancy text is required")
    fields = {"external_id": external_id, "canonical_url": url}
    intro_end = next((i for i, line in enumerate(lines) if DESCRIPTION.match(line)), len(lines))
    intro = lines[:min(intro_end, 18)]
    for line in intro:
        name, separator, value = line.partition(":")
        key = LABELS.get(name.casefold())
        if separator and value.strip() and key:
            fields[key] = value.strip()[:500]
        if not fields.get("currency"):
            fields.update(salary(line))
    for line in lines:
        if re.match(r"^(?:дата публикации|вакансия опубликована|опубликовано)\b", line, re.I):
            value = publication_date(line.partition(":")[2] if ":" in line else line)
            if value:
                fields["published_at"] = value
                break
    if "title" not in fields and intro:
        first = intro[0]
        if 3 <= len(first) <= 150 and not META.match(first) and not salary(first):
            fields["title"] = first
    if intro_end < len(lines):
        description = lines[intro_end:]
    else:
        description = lines[1:] if intro and lines[0] == fields.get("title") else lines
    if description:
        fields["description"] = "\n".join(description)[:40000]
    return [fields], pending
