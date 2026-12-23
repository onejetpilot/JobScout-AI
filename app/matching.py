"""Evidence-based professional matching. No salary, commute or format inputs."""
import re
from functools import lru_cache

from app.description import _lines

WEIGHTS = {"duties": 30, "skills": 25, "experience": 20, "level": 10, "industry": 10, "bonus": 5}
CRITERIA = {"duties": "Задачи", "skills": "Требования", "experience": "Релевантный опыт",
            "level": "Уровень", "industry": "Отрасль", "bonus": "Будет плюсом"}

ROLES = {
    "de": r"data engineer|инженер (?:по )?данным|инженер данных|дата инженер|(?:etl|dwh|хранилищ данных).{0,12}(?:developer|разработчик)|разработчик (?:etl|dwh|хранилищ данных)",
    "bi": r"data analyst|аналитик (?:\w+ ){0,2}данных|bi (?:аналитик|analyst|developer)|аналитик bi|разработчик bi",
    "ds": r"data scientist|дата сайентист|ml engineer",
    "product": r"прод(?:акт|укт)(?:овый)? менеджер|менеджер (?:по )?продукт|product manager|владелец продукта|product owner|руководитель продукта",
    "trade": r"категорийн|байер|buyer|закупк|закупок|ассортимент|товарн\w* аналитик|менеджер товарн",
    "analytics": r"аналитик продаж|коммерческий аналитик|продуктовый аналитик|product analyst|аналитик продукта",
    "digital": r"product owner|владелец продукта|digital product|it product",
    "other": r"тестировщик|менеджер по продажам|продавец|бухгалтер|водитель|дизайнер|юрист|qa engineer",
}
TECH = {
    "postgresql": r"postgres(?:ql)?|постгрес\w*", "sql": r"sql|structured query language",
    "python": r"python|питон", "airflow": r"(?:apache )?airflow", "etl": r"etl|elt",
    "spark": r"(?:apache )?(?:py)?spark", "excel": r"(?:ms |microsoft )?excel|эксель",
    "1с": r"1[сc]", "power bi": r"power ?bi", "dwh": r"dwh|хранилищ\w* данных",
    "витрины": r"витрин\w* данных", "поставщики": r"поставщик\w*",
    "закупки": r"закуп(?:к|ок|оч)\w*", "ассортимент": r"ассортимент\w*",
    "запасы": r"(?:товарн\w* )?(?:запас\w*|остатк\w*)", "переговоры": r"переговор\w*",
    "ценообразование": r"ценообразован\w*", "маржа": r"марж\w*",
    "прогнозирование": r"прогнозир\w*", "аналитика продаж": r"анализ\w* продаж\w*",
    "договоры": r"договор\w*", "roadmap": r"roadmap|дорожн\w* карт\w*",
    "custdev": r"custdev|customer development", "английский": r"английск\w*|english",
}
for name in "kafka clickhouse hadoop hive greenplum git dbt docker kubernetes linux oracle scala java tableau pandas numpy qlik superset sap jira scrum agile".split():
    TECH[name] = name
DOMAINS = {"финансы": r"банковск|финтех|fintech|кредитн", "ритейл": r"ритейл|розничн|retail|торговл|товарн",
           "e-commerce": r"e.commerce|маркетплейс|интернет.магазин", "FMCG": r"fmcg|товар\w* повседневн",
           "цифровые продукты": r"saas|мобильн\w* приложени|цифров\w* продукт|custdev|scrum|backlog",
           "логистика": r"логистик|грузоперевоз", "телеком": r"телеком|мобильн\w* связ",
           "производство": r"производств\w* предприяти|производител|завод"}
LEVELS = {"junior": r"junior|младший|стажер|intern", "middle": r"middle|мидл",
          "senior": r"senior|старший|ведущий|сеньор", "lead": r"team lead|teamlead|руководитель|head of"}
PLUS = re.compile(r"будет (?:плюсом|преимуществом)|желательно|как плюс|плюсом будет|nice to have|приветствуется", re.I)
TERM = re.compile(r"(?:(\d+)\s*(?:лет|года?|years?)\s*)?(?:(\d+)\s*(?:мес\w*\.?|months?))?", re.I)
WORDS = {"одного":1,"один":1,"двух":2,"два":2,"трех":3,"три":3,"четырех":4,"пяти":5,"пять":5}


def norm(s):
    return re.sub(r"[\s–—-]+", " ", (s or "").casefold().replace("ё","е")).strip()


def tags(text, mapping):
    return {key for key, pattern in mapping.items() if re.search(pattern, text)}


@lru_cache(maxsize=512)
def skills(text):
    return {key for key, pattern in TECH.items() if re.search(r"(?<!\w)(?:"+pattern+r")(?!\w)", text)}


def role_tags(text):
    result = tags(norm(text), ROLES)
    if "digital" in result:
        result.discard("product")
    return result


def duration(line):
    m = TERM.fullmatch(line.strip())
    return int(m[1] or 0)*12 + int(m[2] or 0) if m else 0


def minimum(text):
    text = (text or "").casefold().replace("ё","е")
    if re.search("без опыта|не требуется",text):
        return 0
    m = re.search(r"(\d+(?:[.,]\d+)?|\b" + "|".join(WORDS) + r")(?:\s*[-–—]\s*\d+)?\s*(лет|год(?:а|ов)?|years?|мес\w*)\b", text)
    if not m:
        return 12 if "от года" in text else None
    return round(float(WORDS.get(m[1],m[1].replace(",","."))) * (1 if m[2].startswith("мес") else 12))


def split_jobs(lines):
    # HH supplies each employment duration immediately before its employer and role.
    starts = [i for i,line in enumerate(lines) if duration(line)]
    if starts and starts[0] == 0 and len(starts)>1 and not any(role_tags(s) for s in lines[1:starts[1]]):
        starts.pop(0)
    jobs = []
    for i,start in enumerate(starts):
        block = lines[start+1:starts[i+1] if i+1<len(starts) else None]
        title = next((s for s in block[:10] if len(s)<110 and not s.startswith(("-", "•")) and role_tags(s)), "")
        jobs.append((duration(lines[start]), title, "\n".join(block)))
    return jobs


def stems(text):
    skip = {"опыт","работ","данны","компа","задач","обяза","требо","умени","знани","котор","навык","будет"}
    return {s[:5] for s in re.findall(r"[a-zа-я]{4,}",text)} - skip


@lru_cache(maxsize=32)
def profile(roles, experience, explicit, achievements):
    history = norm(" ".join(experience + achievements))
    evidence = norm(" ".join(explicit)+" "+history)
    jobs = split_jobs(experience)
    return {"roles":role_tags(" ".join(roles)), "jobs":jobs, "history":history, "text":evidence,
            "skills":skills(evidence), "stems":stems(history), "domains":tags(history,DOMAINS)}


def candidate(facts):
    return profile(*(tuple(facts.get(key, [])) for key in ("roles","experience","skills","achievements")))


def sections(card):
    return vacancy_sections(card.get("description") or card.get("snippet") or "",
                            card.get("requirements") or "", card.get("responsibilities") or "",
                            tuple(card.get("skills") or []))


@lru_cache(maxsize=256)
def vacancy_sections(text, requirements, responsibilities, listed):
    parts = {k:[] for k in ("duties","mandatory","bonus","context","ignore")}
    section = "context"
    for kind, line in _lines(text):
        if kind == "heading":
            heading = norm(line)
            if PLUS.search(line):
                section = "bonus"
            elif re.search("услови|предлага|преимуществ|почему мы",heading):
                section = "ignore"
            elif re.search("задач|обязан|делать|заниматься",heading):
                section = "duties"
            elif re.search("требован|ожида|важно|стек|навык|кандидат",heading):
                section = "mandatory"
            else:
                section = "context"
        else:
            parts["bonus" if PLUS.search(line) else section].append(line)
    for line in requirements.splitlines():
        if line not in parts["bonus"] and line not in parts["mandatory"]:
            parts["bonus" if PLUS.search(line) else "mandatory"].append(line)
    if responsibilities:
        parts["duties"] = responsibilities.splitlines()
    parts = {k:"\n".join(v) for k,v in parts.items() if k!="ignore"}
    optional = skills(norm(parts["bonus"])) - skills(norm(parts["mandatory"]))
    core = list(dict.fromkeys(s for s in listed if not skills(norm(s)) & optional))
    known = skills(norm(" ".join(core)))
    inferred = skills(norm(parts["mandatory"] or ("" if core else parts["duties"] or parts["context"])))
    parts["skills"] = core + sorted(inferred-known-optional)
    parts["optional"] = sorted(optional)
    return parts


def relevance(target, job):
    if target & job:
        return 1.
    for family, ratio in [({"de","bi"},.55), ({"bi","analytics"},.7),
                          ({"product","trade"},.8), ({"product","digital"},.45),
                          ({"analytics","product","trade"},.45), ({"ds","de","bi"},.3)]:
        if target & family and job & family:
            return ratio
    return 0.


def evidence_for(card, facts):
    person = candidate(facts)
    title = card.get("title") or ""
    target = role_tags(title)
    job = sections(card)
    body = norm(" ".join([title, job["mandatory"], job["duties"], job["context"]]))
    industry = tags(body,DOMAINS)
    if "product" in target and "цифровые продукты" in industry and not target & {"trade"}:
        target = (target - {"product"}) | {"digital"}
    direct = relevance(target,person["roles"])
    if not target:
        direct = float(any(norm(role) and norm(role) in norm(title) for role in facts.get("roles", [])))
    history = [(months, relevance(target, role_tags(role)), role, text)
               for months, role, text in person["jobs"]]
    relevant = sum(months * factor for months, factor, _, _ in history)
    affinity = max([direct]+[factor*.85 for _,factor,_,_ in history])
    return person, job, direct, affinity, relevant, industry, history


def supported(skill, person):
    term = norm(skill)
    if not term:
        return False
    if re.search(r"(?<!\w)"+re.escape(term)+r"(?!\w)", person["text"]):
        return True
    concepts = skills(term)
    return bool(concepts and concepts <= person["skills"])


def score(card, facts, weights, profile_id, semantic=None):
    person, job, direct, affinity, months, industry, history = evidence_for(card, facts)
    values, matched, gaps = {}, [], []
    stated = skills(norm(job["mandatory"]))
    if job["skills"] and person["text"]:
        for term in job["skills"]:
            (matched if supported(term,person) else gaps).append(term)
        values["skills"] = len(matched)/len(job["skills"])
        if stated:
            values["skills"] = .75*len(stated & person["skills"])/len(stated) + .25*values["skills"]
    if job["optional"] and person["text"]:
        values["bonus"] = len(person["skills"].intersection(job["optional"]))/len(job["optional"])
    if industry and person["history"]:
        values["industry"] = len(industry & person["domains"])/len(industry)
    tasks = norm(job["duties"] or job["mandatory"] or job["context"])
    if tasks and (person["history"] or person["roles"]):
        words = stems(tasks)
        lexical = min(1, 2*len(words & person["stems"])/max(1,len(words)))
        concepts = skills(tasks)
        overlap = len(concepts & person["skills"])/len(concepts) if concepts else lexical
        values["duties"] = .55*affinity + .25*overlap + .2*lexical
    # The explicit minimum in the advert is more precise than HH's broad range.
    required = next((minimum(s) for s in job["mandatory"].splitlines()
                     if "опыт" in norm(s) and minimum(s) is not None), minimum(card.get("experience")))
    if required and history and any(role_tags(role) for _,_,role,_ in history) and role_tags(card.get("title")):
        values["experience"] = min(months/required,1)
    elif required and not history:
        # A total from the header alone cannot establish domain-specific tenure.
        durations = [minimum(x) for x in facts.get("experience",[]) if not duration(x)]
        actual = max((x for x in durations if x),default=0)
        if actual and (direct or not person["roles"]):
            values["experience"] = min(actual/required,1)
    level = tags(norm(card.get("title")), LEVELS)
    if level:
        documented = tags(norm(" ".join(role for _,factor,role,_ in history if factor)), LEVELS)
        if documented:
            values["level"] = float(bool(documented & level))
        elif months:
            years = {"junior":0, "middle":2, "senior":4, "lead":5}
            values["level"] = min(1,months/max(1,12*min(years[k] for k in level)))

    if semantic:
        for key in ("duties","skills","industry","bonus"):
            rating = semantic.get(key)
            if rating is None or rating < 0 or key not in values:
                continue
            # An ordinal judgement can refine an observed criterion, never invent one.
            delta = rating/4 - values[key]
            values[key] += max(-.15, min(.15, .45*delta))
    weight = sum(weights[k] for k in values)
    coverage = round(100*weight/max(1,sum(weights.values())))
    points = round(100*sum(weights[k]*v for k,v in values.items())/weight) if weight else None
    weak = bool(person["roles"] and not affinity and values.get("duties",0)<.45)
    if points is not None:
        if weak:
            points = min(points,49)
        elif direct < .5 and person["roles"]:
            points = round(points * (.82 + .18*direct))
        if values.get("experience",1)<.5 and required and required>=24:
            points = round(points * (.85 + .3*values["experience"]))
        for line in job["mandatory"].splitlines():
            if re.search(r"обязател|строго",line,re.I) and not re.search(r"не\s*обязател|\bили\b",line,re.I):
                if skills(norm(line)) - person["skills"]:
                    points = min(points,59)
                    break
    preliminary = weak or coverage < 40 or card.get("completeness") != "full"
    return dict(score=points, coverage=coverage, breakdown=values, matched_skills=matched, gaps=gaps,
                explanation="", status="PRELIMINARY" if preliminary else "READY")


def excerpt(text, limit):
    if len(text)<=limit:
        return text
    return text[:limit*2//3] + "\n…\n" + text[-limit//3:]


def model_input(card, facts):
    person, job, _, _, _, _, history = evidence_for(card, facts)
    work = []
    for months,_,role,text in history:
        work.append({"months":months,"role":role,"evidence":excerpt(text, max(200,3900//len(history)))})
    return {
        "vacancy": {"title":card.get("title"), "experience":card.get("experience"),
                    "duties":excerpt(job["duties"] or job["context"],1800),
                    "requirements":excerpt(job["mandatory"],1800), "skills":job["skills"][:40],
                    "optional":excerpt(job["bonus"],600)},
        "resume": {"roles":facts.get("roles",[]), "skills":facts.get("skills",[]),
                   "experience":work or excerpt(person["history"],3900),
                   "achievements":excerpt("\n".join(facts.get("achievements",[])),800),
                   "education":excerpt("\n".join(facts.get("education",[])),400)}
    }
