from urllib.parse import urlencode


def search_url(phrase, cfg, remote=False):
    params = {"text": f"NAME:({phrase})", "search_field": "name", "search_period": cfg.get("days", 7)}
    if remote:
        params["work_format"] = "REMOTE"
    else:
        params["area"] = ["1", "2019"]
    if cfg.get("salary"):
        params["salary"] = cfg["salary"]
    if not cfg.get("include_no_salary", True):
        params["only_with_salary"] = "true"
    if cfg.get("experience"):
        params["experience"] = cfg["experience"]
    return "https://hh.ru/search/vacancy?" + urlencode(params, doseq=True)
