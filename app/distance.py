"""Local straight-line distances. Station data from https://api.hh.ru/metro/1."""
import json
import math
import re
from pathlib import Path
from urllib.parse import urlencode

# Approximate centre of ЖК Красногорский, Нахабино.
ORIGIN = (55.8515, 37.1917)


def normalize(name):
    return " ".join(name.lower().replace("ё", "е").replace(".", ". ").split())


STATIONS = {}
for station in json.loads(Path(__file__).with_name("moscow_stations.json").read_text(encoding="utf-8-sig")):
    STATIONS.setdefault(normalize(station["name"]), station)


def point(lat, lng):
    try:
        lat, lng = float(lat), float(lng)
    except (ValueError, TypeError, OverflowError):
        return None
    if -90 <= lat <= 90 and -180 <= lng <= 180 and (lat or lng):
        return lat, lng


def km(lat, lng):
    a, b = map(math.radians, ORIGIN)
    c, d = map(math.radians, (lat, lng))
    h = math.sin((c-a)/2)**2 + math.cos(a)*math.cos(c)*math.sin((d-b)/2)**2
    return round(12742 * math.asin(math.sqrt(min(1, h))), 3)


def estimate(address, lat=None, lng=None):
    coords = point(lat, lng)
    if coords:
        return km(*coords), None
    parts = [normalize(p) for p in re.split(r"[,·;]", address or "")]
    if not re.search(r"\b(москва|московская область|красногорск|нахабино|химки|котельники|"
                     r"люберцы|мытищи|одинцово|реутов|долгопрудный|подольск|балашиха)\b", parts[0]):
        return None, None
    for part in parts[1:]:
        name = re.sub(r"^(?:метро|м\.|мцд[-\d]*|мцк)\s*", "", part).strip(" «»")
        if station := STATIONS.get(name):
            return km(station["lat"], station["lng"]), station["name"]
    return None, None


def route_url(card):
    coords = point(card.get("work_lat"), card.get("work_lng"))
    end = ",".join(map(str, coords)) if coords else card.get("work_address")
    if not end:
        return ""
    if not coords:
        pieces = [p.strip() for p in end.split("·")[0].split(",")]
        street = [p for p in pieces[1:] if normalize(p) not in STATIONS]
        if street:
            end = ", ".join([pieces[0], *street])
        elif card.get("distance_station"):
            station = STATIONS[normalize(card["distance_station"])]
            end = f"{station['lat']},{station['lng']}"
    return "https://yandex.ru/maps/?" + urlencode({"rtext": f"{ORIGIN[0]},{ORIGIN[1]}~{end}", "rtt": "mt"})
