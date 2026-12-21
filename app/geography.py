"""Eligibility after card enrichment. HH area 2019 is bundled for offline use."""
import json
from pathlib import Path
import re


def norm(value):
    return " ".join((value or "").casefold().replace("ё", "е").split())


def locality(name):
    name = norm(name).split(" (")[0]
    return re.sub(r"^(?:г\. ?|город |городской округ |деревня |село |поселок городского типа |рабочий поселок |поселок )", "", name)


LOCAL = {locality(n) for n in json.loads(Path(__file__).with_name("moscow_localities.json").read_text("utf8"))}
LOCAL.update({"москва", "зеленоград", "щербинка", "троицк", "новомосковский административный округ",
              "троицкий административный округ", "новая москва", "тлпх дроздово-2", "института полиомиелита",
              "лелечи", "соколово", "мотяково", "елино", "николо-хованское", "большое руново",
              "липуниха", "ложки", "кардо-лента", "наугольное"})
MOSCOW = re.compile(r"\b(?:москва|московская обл(?:асть)?|moscow)\b")
REMOTE = re.compile(r"\b(?:удален(?:но|ка|ная|ной|ную|ный|ном)|дистанционн\w*|remote|telecommute)\b")
OFFER = re.compile(r"\b(?:удаленно|удаленка|дистанционно|remote|работа из дома|"
                   r"(?:удаленн|дистанционн)(?:ой|ая|ую|ый|ом|ого) "
                   r"(?:(?:или|и) (?:частично удаленная|гибридный) )?(?:работ[аыу]|формат[ае]?|режим[ае]?))\b")
NEGATION = re.compile(r"\b(?:без|нет|не|невозможна|обучение|обучаться|только гибрид|исключен\w*)\b")


def remote_offered(card):
    explicit = norm(card.get("work_format"))
    if explicit:
        return bool(REMOTE.search(explicit))
    if card.get("remote_hit") or REMOTE.search(norm(card.get("inferred_format"))):
        return True
    for key in ("title", "conditions", "description", "snippet"):
        for line in re.split(r"[\n;.!?]", card.get(key) or ""):
            value = norm(line)
            for match in OFFER.finditer(value):
                before = value[max(0,match.start()-25):match.start()]
                if "частично" not in before and not NEGATION.search(before + " " + value[match.end():match.end()+25]):
                    return True
    return False


def outside_scope(card):
    city, region = norm(card.get("area")), norm(card.get("area_region"))
    if not city and not region:
        return False
    if MOSCOW.search(city) or MOSCOW.search(region) or MOSCOW.search(norm(card.get("work_address"))):
        return False
    if not region and locality(city) in LOCAL:
        return False
    return not remote_offered(card)
