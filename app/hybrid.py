import re
from functools import lru_cache


ANALYST_QUERIES = (
    "продуктовый аналитик", "Product Analyst", "аналитик продукта",
    "продуктовый бизнес-аналитик", "Product Business Analyst",
    "продуктовый системный аналитик", "системный аналитик DWH",
    "бизнес-аналитик DWH", "аналитик платформы данных",
    "аналитик Customer Data Platform", "Data Platform Analyst",
    "аналитик витрин данных", "Analytics Engineer",
)


def words(text):
    return " ".join(re.findall(r"\w+", (text or "").casefold().replace("ё", "е").replace("_", " ")))


@lru_cache(maxsize=256)
def _needle(phrase):
    return f" {words(phrase)} "


def match_title(title, queries=ANALYST_QUERIES):
    normalized = f" {words(title)} "
    return next((q for q in queries if _needle(q) != "  " and _needle(q) in normalized), None)
