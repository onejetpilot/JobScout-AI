import re
from collections import Counter, defaultdict

from app.db import rows
from app.talent import active_versions, exact, resume_match_facts


ROLES = {1: "Дата-инженер", 2: "Продакт-менеджер", 3: "Продукты и платформы данных"}
PRODUCT = re.compile(r"\b(?:product (?:manager|owner)|(?:менеджер|владелец|руководитель) (?:по )?продукт[ау]|владелец платформы)\b")
DATA = re.compile(r"\b(?:data|bi|dwh|данных|аналитической платформы)\b")
TITLE_PATTERNS = {
    1: re.compile(r"\b(?:data\s*engineer|дата\s*инженер|инженер (?:по (?:работе с |обработке )?)?(?:данных|данными))\b"),
    2: re.compile(r"\b(?:product\s*manager|продакт\s*менеджер|продуктовый менеджер|менеджер (?:по )?продукт(?:а|ов|у|ам))\b"),
}
SKILLS = {
    "apache airflow": "Airflow", "airflow": "Airflow", "apache spark": "Spark", "spark": "Spark",
    "apache kafka": "Kafka", "kafka": "Kafka", "postgres": "PostgreSQL", "postgresql": "PostgreSQL",
    "python": "Python", "sql": "SQL", "etl": "ETL", "dwh": "DWH", "ms excel": "Excel",
    "microsoft excel": "Excel", "excel": "Excel", "a/b тесты": "A/B-тестирование",
    "a/b-тесты": "A/B-тестирование", "a/b-тестирование": "A/B-тестирование",
}


def direction(card, broad=False):
    if broad:
        ids = card["profiles"]
        if 3 in ids:
            return 3
    else:
        title = re.sub(r"[\s‐‑–—_-]+", " ", (card["title"] or "").casefold())
        if PRODUCT.search(title) and DATA.search(title):
            return 3
        ids = [key for key, pattern in TITLE_PATTERNS.items() if pattern.search(title)]
    return ids[0] if len(ids) == 1 else None


def skill_ranking(cards):
    counts = Counter()
    labels = {}
    tagged = 0
    for card in cards:
        seen = set()
        for raw in card["skills"] or []:
            if not isinstance(raw, str) or not raw.strip():
                continue
            label = " ".join(raw.split())
            label = SKILLS.get(label.casefold(), label)
            key = label.casefold()
            labels.setdefault(key, label)
            seen.add(key)
        if seen:
            tagged += 1
            counts.update(seen)
    return tagged, [
        dict(skill=labels[key], count=n, share=round(100 * n / tagged, 1))
        for key, n in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:20]
    ]


def words(text):
    return " ".join(re.findall(r"\w+", (text or "").casefold().replace("ё", "е").replace("_", " ")))


def catalogue(cards, profiles, hits):
    titles = {}
    by_query = defaultdict(set)
    for hit in hits:
        by_query[hit["profile"], hit["phrase"]].add(hit["id"])
    normalized = {}
    for card in cards:
        title = " ".join((card["title"] or "").split())
        if title:
            titles.setdefault(title.casefold(), {"title":title, "cards":[]})["cards"].append(card)
        normalized[card["id"]] = " " + words(title) + " "
    searches = []
    for profile in profiles:
        for phrase in dict.fromkeys(profile["queries"]):
            if not phrase.strip():
                continue
            actual = by_query[profile["id"], phrase]
            needle = " " + words(phrase) + " "
            sample = [c for c in cards if c["id"] in actual or
                      (needle.strip() and needle in normalized[c["id"]])]
            tagged, ranking = skill_ranking(sample)
            searches.append(dict(profile=profile["id"], phrase=phrase, cards=sample,
                                 confirmed=sum(c["id"] in actual for c in sample),
                                 tagged=tagged, top=ranking[:3]))
    return searches, dict(sorted(titles.items()))


def markets(conn, profiles, selected=0, scope="search", phrase="", title="", include_all=False):
    cards = rows(conn, """
        SELECT v.id,v.title,v.skills,ARRAY(SELECT profile_id FROM vacancy_profiles WHERE vacancy_id=v.id) AS profiles
        FROM vacancies v WHERE :include_all OR (v.availability_status='ACTIVE'
        AND NOT EXISTS (SELECT FROM applications a WHERE a.vacancy_id=v.id AND a.hidden))
        ORDER BY v.id
    """, include_all=include_all)
    hits = rows(conn, """
        SELECT DISTINCT p.vacancy_id AS id,(item->>'profile')::integer AS profile,item->>'phrase' AS phrase
        FROM browser_query_hits h JOIN search_runs r ON r.id=h.run_id
        JOIN vacancy_publications p ON p.external_id=h.external_id
        CROSS JOIN LATERAL (SELECT r.browser_cursor->'plan'->h.query_index AS item) plan
        WHERE r.adapter = 'hh_browser_search' AND item IS NOT NULL
    """)
    searches, titles = catalogue(cards, profiles, hits)
    groups = []
    if scope == "search":
        for item in searches:
            if item["profile"] == selected and item["phrase"] == phrase:
                groups.append((selected, phrase, item["cards"]))
    elif scope == "title":
        item = titles.get(title.casefold())
        if item:
            ids = {i for c in item["cards"] for i in c["profiles"]}
            groups.append((next(iter(ids)) if len(ids)==1 else 0, item["title"], item["cards"]))
    else:
        broad = scope == "profile"
        samples = defaultdict(list)
        for card in cards:
            samples[direction(card, broad)].append(card)
        for p in profiles:
            if not selected or selected == p["id"]:
                name = p["name"] if broad else ROLES.get(p["id"], p["name"])
                groups.append((p["id"], name, samples[p["id"]]))
    versions = active_versions(conn)
    result = []
    for profile_id, name, sample in groups:
        tagged, ranking = skill_ranking(sample)
        pay = rows(conn, """
            SELECT currency,salary_gross,count(*) AS sample,
                count(salary_from) AS n_from,count(salary_to) AS n_to,
                round(avg(salary_from)) AS avg_from,round(avg(salary_to)) AS avg_to,
                percentile_disc(0.25) WITHIN GROUP (ORDER BY salary_from) AS p25,
                percentile_disc(0.5) WITHIN GROUP (ORDER BY salary_from) AS median_from,
                percentile_disc(0.5) WITHIN GROUP (ORDER BY salary_to) AS median_to,
                percentile_disc(0.75) WITHIN GROUP (ORDER BY salary_to) AS p75
            FROM vacancies WHERE id=ANY(CAST(:ids AS bigint[]))
            AND (salary_from IS NOT NULL OR salary_to IS NOT NULL)
            GROUP BY 1,2 ORDER BY 3 DESC,1,2
        """, ids=[c["id"] for c in sample])
        gaps = []
        for version in versions:
            if version["profile_id"] == profile_id:
                known = " ".join(resume_match_facts(version)["skills"])
                gaps.append((version["name"], [r for r in ranking if not exact(r["skill"], known)][:8]))
        result.append(dict(name=name, id=profile_id,
                           total=len(sample), tagged=tagged, ranking=ranking, pay=pay, gaps=gaps,
                           paid=sum(row["sample"] for row in pay), cards=sample))
    unnamed = len(cards) - sum(len(item["cards"]) for item in titles.values())
    return result, searches, titles, unnamed
