import re
from urllib.parse import urlencode

AREA_NAMES = {"москва": ["1"], "московская область": ["2019"],
              "москва и московская область": ["1", "2019"]}


def search_url(phrase, cfg):
    params = {"text": f"NAME:({phrase})", "search_field": "name", "search_period": cfg.get("days", 7)}
    area_ids = re.findall(r"\b[0-9]+\b", str(cfg.get("area_id") or ""))
    area_ids = area_ids or AREA_NAMES.get((cfg.get("region") or "").strip().casefold())
    if area_ids:
        params["area"] = list(dict.fromkeys(area_ids))
    if cfg.get("salary"):
        params["salary"] = cfg["salary"]
    if not cfg.get("include_no_salary", True):
        params["only_with_salary"] = "true"
    if cfg.get("experience"):
        params["experience"] = cfg["experience"]
    if cfg.get("remote"):
        params["work_format"] = "REMOTE"
    return "https://hh.ru/search/vacancy?" + urlencode(params, doseq=True)
