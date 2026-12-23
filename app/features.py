import csv
import io
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import HTTPException, Request
from fastapi.responses import Response
from openpyxl import Workbook
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app.config import engine, settings
from app.db import digest, encode, one, query, rows
from app.sources import MAX_BYTES
from app.talent import (
    ALGORITHM, CATEGORIES, CRITERIA, DEFAULT_THRESHOLDS, LLMProvider, WEIGHTS, active_versions, display_score,
    assess, current_recommendations, has_letter_facts, resume_match_facts, exact, extract_resume, match_key, preferences, save_original, set_preference,
)
from app.work import resume_version
from app.navigation import card_url


def select_comparisons(conn, ids, enabled):
    cards = rows(conn, """
        UPDATE vacancies SET compare_selected=:enabled WHERE id=ANY(:ids)
        RETURNING *
        """, ids=ids, enabled=enabled)
    if not enabled:
        return
    versions = active_versions(conn)
    weights = preferences(conn, "weights", WEIGHTS)
    for card in cards:
        if len((card["description"] or card["snippet"] or "").strip()) >= 40:
            for version in versions:
                assess(conn, card, version, weights, refresh=True)


def actual_matches(conn, card, versions=None, weights=None):
    versions = active_versions(conn) if versions is None else versions
    weights = preferences(conn, "weights", WEIGHTS) if weights is None else weights
    result = []
    for version in versions:
        keys = {match_key(card, version, weights)}
        if settings.ollama_model:
            keys.add(match_key(card, version, weights, settings.ollama_model))
        saved = one(conn, """
            SELECT * FROM vacancy_matches WHERE input_hash=ANY(:keys) AND algorithm_version=:algorithm
            ORDER BY analysis IS NOT NULL DESC,id DESC LIMIT 1
            """, keys=list(keys), algorithm=ALGORITHM)
        result.append({"resume": version, "match": display_score(saved) if saved else None})
    return sorted(result, key=lambda item: (
        item["match"] is not None and item["match"]["score"] is not None,
        (item["match"]["score"] or 0) if item["match"] else 0,
        item["match"]["coverage"] if item["match"] else 0,
    ), reverse=True)


def safe_cell(value):
    if isinstance(value, str):
        # XLSX forbids XML control characters. Guard both Excel import paths.
        value = "".join(ch for ch in value if ord(ch) >= 32 or ch in "\t\r\n")
        if value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@")):
            value = "'" + value
        return value[:32000]
    if isinstance(value, datetime):
        return value.isoformat()
    return value


EXPORT_FIELDS = (
    ("canonical_url", "Ссылка HH"), ("title", "Вакансия"), ("employer_name", "Компания"),
    ("area", "Регион"), ("salary_from", "От"), ("salary_to", "До"), ("currency", "Валюта"),
    ("salary_gross", "До вычета налогов"), ("published_at", "Опубликована"),
    ("first_seen_at", "Обнаружена"), ("last_checked_at", "Проверена"),
    ("availability_status", "Доступность"), ("stage", "Этап отклика"), ("notes", "Заметки"),
    ("work_address", "Адрес работы"), ("work_format", "Формат работы"), ("inferred_format", "Формат по описанию"),
)


def download(conn, cards, format):
    sheets = {"Вакансии": [[label for _, label in EXPORT_FIELDS]]}
    for item in cards:
        sheets["Вакансии"].append([safe_cell(item[key]) for key, _ in EXPORT_FIELDS])
    ids = [item["id"] for item in cards]
    events = rows(conn, """
        SELECT a.vacancy_id,v.canonical_url,a.happened_at,a.details FROM application_events a
        JOIN vacancies v ON v.id=a.vacancy_id WHERE a.vacancy_id=ANY(:ids) ORDER BY a.id
        """, ids=ids)
    history = [["Ссылка HH", "Дата", "Исходный этап", "Новый этап", "Заметка"]]
    for event in events:
        d = event["details"]
        history.append([safe_cell(v) for v in (
            event["canonical_url"], event["happened_at"], d.get("from"), d.get("to"), d.get("notes"),
        )])
    if format == "history.csv":
        sheets = {"История": history}
    elif format == "xlsx":
        sheets["История"] = history
    if format == "xlsx":
        out = io.BytesIO()
        book = Workbook(write_only=True)
        for title, values in sheets.items():
            sheet = book.create_sheet(title)
            for row in values:
                sheet.append(row)
        book.save(out)
        kind = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        content = out.getvalue()
    else:
        out = io.StringIO(newline="")
        csv.writer(out).writerows(next(iter(sheets.values())))
        kind, content = "text/csv; charset=utf-8", out.getvalue().encode("utf-8-sig")
    return Response(content, media_type=kind, headers={"Content-Disposition": f'attachment; filename="jobscout.{format}"'})


def list_order(conn, params, criteria, values, orderings):
    sort = params.get("sort")
    if sort not in ("score_desc", "score_asc"):
        return "", orderings.get(sort, orderings["new"]), None
    ids = [r["id"] for r in rows(conn, """
        SELECT v.id FROM vacancies v LEFT JOIN applications a ON a.vacancy_id=v.id
        """ + criteria, **values)]
    matches = {m["vacancy_id"]: m for m in current_recommendations(
        conn, limit=None, ids=ids, selected_only=False
    )} if ids else {}
    profile = values.get("profile")
    values["rank_ids"] = list(matches)
    values["rank_scores"] = [
        max((float(s["score"]) for s in m["scores"].values()
             if s and (not profile or profile == 3 or s["profile_id"] == profile)), default=None)
        for m in matches.values()
    ]
    join = """ LEFT JOIN unnest(CAST(:rank_ids AS bigint[]), CAST(:rank_scores AS real[]))
               AS ranking(vid,points) ON ranking.vid=v.id """
    direction = "DESC" if sort == "score_desc" else "ASC"
    return join, f"ranking.points {direction} NULLS LAST, v.first_seen_at DESC", matches


def register(app, page, form, go, vacancy, profiles, list_sql, filter_vacancies, orderings):
    @app.get("/resumes")
    def resumes(request: Request):
        with engine.connect() as conn:
            entries = rows(conn, """
                SELECT r.*,p.name AS profile_name,v.source_text,v.original_name,v.facts,v.created_at AS version_at,
                       v.id AS version_id,
                       (SELECT facts FROM resume_suggestions WHERE version_id=v.id) AS proposed,
                       (SELECT count(*) FROM vacancies card
                          WHERE (card.compare_selected OR card.availability_status='ACTIVE') AND length(trim(coalesce(nullif(card.description,''),card.snippet,'')))>=40
                            AND card.availability_status NOT IN ('ARCHIVED','UNAVAILABLE')
                            AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.vacancy_id=card.id AND (a.hidden OR a.stage='SKIPPED'))
                       ) AS eligible,
                       (SELECT count(DISTINCT m.vacancy_id) FROM vacancy_matches m JOIN vacancies card ON card.id=m.vacancy_id
                          WHERE (card.compare_selected OR card.availability_status='ACTIVE') AND m.resume_version_id=v.id AND m.algorithm_version=:algorithm AND m.model_id=''
                            AND m.created_at>=card.updated_at
                            AND length(trim(coalesce(nullif(card.description,''),card.snippet,'')))>=40
                            AND card.availability_status NOT IN ('ARCHIVED','UNAVAILABLE')
                            AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.vacancy_id=card.id AND (a.hidden OR a.stage='SKIPPED'))
                       ) AS recalculated
                FROM resumes r JOIN search_profiles p ON r.profile_id=p.id
                JOIN LATERAL (SELECT * FROM resume_versions WHERE resume_id=r.id ORDER BY id DESC LIMIT 1) v ON true
                ORDER BY r.archived_at IS NOT NULL,r.profile_id,r.id
                """, algorithm=ALGORITHM)
            archive = rows(conn, """
                SELECT id,resume_id,created_at,original_name FROM resume_versions ORDER BY id DESC
                """)
            available = profiles(conn)
        return page(request, "resumes.html", title="Резюме", resumes=[dict(r, ready=has_letter_facts(r), suggestions=r["proposed"] or resume_match_facts(r)) for r in entries], versions=archive,
                    profiles=available, categories=CATEGORIES)

    @app.post("/resumes")
    async def save_resume(request: Request):
        data = await form(request)
        action = data.get("action", "save")
        upload = data.get("file")
        filename, raw, extracted = None, None, None
        if isinstance(upload, UploadFile) and upload.filename:
            filename = Path(upload.filename.replace("\\", "/")).name[:180]
            raw = await upload.read(MAX_BYTES + 1)
            extracted = await run_in_threadpool(extract_resume, filename, raw)
        source_text = data.get("source_text", "")[:60000].strip()
        if extracted is not None:
            source_text = extracted
        facts = {key: [line.strip()[:500] for line in data.get(key, "").splitlines()
                      if line.strip()][:600] for key in CATEGORIES}
        name = data.get("name", "").strip()[:160]
        profile = int(data.get("profile", 1))
        old = int(data.get("id") or 0)
        if not name or profile not in (1, 2, 3):
            raise ValueError("resume")
        if action == "extract":
            filename_key = None
            if raw is not None:
                filename_key = await run_in_threadpool(save_original, raw, filename)
            return page(request, "resume_review.html", title="Проверка резюме", name=name, old=old,
                        profile=profile, source_text=source_text, facts=resume_match_facts({"facts": facts, "source_text": source_text}), categories=CATEGORIES,
                        filename=filename, original_key=filename_key)
        def save():
            with engine.begin() as conn:
                if old:
                    resume = one(conn, "SELECT id FROM resumes WHERE id=:id FOR UPDATE", id=old)
                    if not resume:
                        raise HTTPException(404, "Резюме не найдено.")
                    if action in ("archive", "restore"):
                        value = "now()" if action == "archive" else "NULL"
                        query(conn, f"UPDATE resumes SET archived_at={value} WHERE id=:id", id=old)
                        return
                    query(conn, "UPDATE resumes SET name=:name,profile_id=:profile WHERE id=:id",
                          name=name, profile=profile, id=old)
                    resume_id = old
                else:
                    resume_id = one(conn, "INSERT INTO resumes(name,profile_id) VALUES (:name,:profile) RETURNING id",
                                    name=name, profile=profile)["id"]
                previous = one(conn, "SELECT * FROM resume_versions WHERE resume_id=:id ORDER BY id DESC LIMIT 1", id=resume_id)
                original_name = filename if raw is not None else previous["original_name"] if previous else None
                original_key = save_original(raw, filename) if raw is not None else previous["original_key"] if previous else None
                if action == "review":
                    candidate = data.get("original_key", "")
                    import re
                    if re.fullmatch(r"[0-9a-f]{64}\.(pdf|docx|txt)", candidate):
                        if (settings.private_dir / "resumes" / candidate).is_file():
                            original_key, original_name = candidate, Path(data.get("original_name", "Резюме")).name[:180]
                fingerprint = digest([source_text, facts, original_key, profile])
                if not previous or previous["fingerprint"] != fingerprint:
                    query(conn, """
                        INSERT INTO resume_versions(resume_id,source_text,original_name,original_key,facts,fingerprint)
                        VALUES (:id,:text,:name,:key,CAST(:facts AS jsonb),:hash)
                        """, id=resume_id, text=source_text, name=original_name, key=original_key,
                          facts=encode(facts), hash=fingerprint)
        await run_in_threadpool(save)
        return go("/resumes")

    @app.post("/resumes/{resume_id}/delete")
    async def delete_resume(request: Request, resume_id: int):
        await form(request)

        def delete():
            with engine.begin() as conn:
                resume = one(conn, "SELECT id FROM resumes WHERE id=:id FOR UPDATE", id=resume_id)
                if not resume:
                    return True
                versions = rows(conn, """
                    SELECT id FROM resume_versions WHERE resume_id=:id ORDER BY id FOR UPDATE
                    """, id=resume_id)
                version_ids = [version["id"] for version in versions]
                references = one(conn, """
                    SELECT EXISTS (SELECT 1 FROM applications WHERE resume_version_id=ANY(:ids))
                        OR EXISTS (SELECT 1 FROM cover_letters WHERE resume_version_id=ANY(:ids)) AS in_use
                    """, ids=version_ids)
                if references["in_use"]:
                    return False
                query(conn, "DELETE FROM auto_match_attempts WHERE resume_version_id=ANY(:ids)", ids=version_ids)
                query(conn, "DELETE FROM vacancy_matches WHERE resume_version_id=ANY(:ids)", ids=version_ids)
                query(conn, "DELETE FROM resume_versions WHERE resume_id=:id", id=resume_id)
                query(conn, "DELETE FROM resumes WHERE id=:id", id=resume_id)
                return True

        if await run_in_threadpool(delete):
            return go("/resumes")
        return page(request, "message.html", status_code=409, title="Резюме используется",
                    message="Резюме связано с откликом или письмом. Его можно архивировать в разделе «Резюме».")

    @app.get("/resumes/version/{version_id}")
    def view_resume(request: Request, version_id: int):
        with engine.connect() as conn:
            item = resume_version(conn, version_id)
        if not item:
            raise HTTPException(404)
        return page(request, "resume_version.html", title=item["name"], item=item, categories=CATEGORIES)

    @app.get("/recommendations")
    def recommendations(request: Request, profile: int = 0, minimum: int = 0, q: str = "", number: int = 1, sort_resume: int = 0):
        with engine.connect() as conn:
            if profile == 3:
                ids = query(conn, "SELECT vacancy_id FROM vacancy_profiles WHERE profile_id=3").scalars().all()
                ranked = current_recommendations(conn, 0, minimum, limit=None, search=q, ids=ids) if ids else []
            else:
                ranked = current_recommendations(conn, profile, minimum, limit=None, search=q)
            if sort_resume:
                ranked.sort(key=lambda row: (row["scores"].get(sort_resume) or {}).get("score", -1), reverse=True)
            number = max(1, min(number, (len(ranked) + 29) // 30))
            offset = (number - 1) * 30
            available = profiles(conn)
            thresholds = preferences(conn, "thresholds", DEFAULT_THRESHOLDS)
            jobs = rows(conn, "SELECT * FROM job_runs WHERE job_type='analysis' ORDER BY id DESC LIMIT 10")
        return page(request, "recommendations.html", title="Рекомендации", items=ranked[offset:offset+30], profiles=available, q=q, number=number, total=len(ranked),
                    selected=profile, minimum=minimum, thresholds=thresholds, jobs=jobs, sort_resume=sort_resume,
                    resume_names=ranked[0]["resume_names"] if ranked else {})

    @app.post("/vacancies/{vacancy_id}/analyze")
    async def analyze(request: Request, vacancy_id: int):
        data = await form(request)
        def save():
            with engine.begin() as conn:
                vacancy(conn, vacancy_id)
                select_comparisons(conn, [vacancy_id], data.get("action") != "remove")
        await run_in_threadpool(save)
        back = data.get("back", "")
        if back.startswith(("/vacancies?", "/archive?", "/applications?")):
            return go(back)
        return go(card_url(vacancy_id, data.get("nav")))

    @app.post("/jobs/{job_id}/cancel")
    async def cancel_job(request: Request, job_id: int):
        data = await form(request)
        def save():
            with engine.begin() as conn:
                query(conn, """
                    UPDATE job_runs SET status='CANCELLED',finished_at=now()
                    WHERE id=:id AND status IN ('QUEUED','RUNNING')
                    """, id=job_id)
        await run_in_threadpool(save)
        return go("/recommendations")

    @app.get("/export/{format}")
    def export(request: Request, format: str, view: str = ""):
        if format not in ("csv", "xlsx", "history.csv"):
            raise HTTPException(404)
        criteria, values = filter_vacancies(dict(request.query_params), view == "/archive", view == "/applications")
        with engine.connect() as conn:
            join, order, _ = list_order(conn, request.query_params, criteria, values, orderings)
            return download(conn, rows(conn, list_sql + join + criteria + f" ORDER BY {order},v.id DESC", **values), format)

    @app.post("/bulk")
    async def bulk(request: Request):
        data = await form(request)
        ids = sorted({int(i) for i in data.getlist("ids") if i.isascii() and i.isdigit() and len(i) < 19})
        if not ids or len(ids) > 30:
            raise ValueError("selection")
        action = data.get("action")
        def save():
            with engine.begin() as conn:
                records = rows(conn, list_sql + " WHERE v.id=ANY(:ids) ORDER BY v.id", ids=ids)
                if action == "export":
                    return download(conn, records, "xlsx")
                if action in ("analyze", "remove_comparison"):
                    select_comparisons(conn, ids, action == "analyze")
                elif action in ("hide", "favorite"):
                    flag = "hidden" if action == "hide" else "favorite"
                    for card in records:
                        vacancy(conn, card["id"], lock=True)
                        existing = one(conn, "SELECT * FROM applications WHERE vacancy_id=:id", id=card["id"])
                        if existing and existing[flag]:
                            continue
                        query(conn, f"""
                            INSERT INTO applications(vacancy_id,{flag}) VALUES (:id,true)
                            ON CONFLICT(vacancy_id) DO UPDATE SET {flag}=true,updated_at=now()
                            """, id=card["id"])
                        stage = existing["stage"] if existing else "NEW"
                        query(conn, "INSERT INTO application_events(vacancy_id,details) VALUES (:id,CAST(:details AS jsonb))",
                              id=card["id"], details=encode({"from": stage, "to": stage, flag: True}))
            back = data.get("back", "")
            if back.startswith(("/vacancies?", "/archive?", "/applications?")):
                return go(back)
            return go("/recommendations" if action == "analyze" else "/vacancies?reset=1")
        return await run_in_threadpool(save)

    @app.get("/analytics")
    def analytics(request: Request, profile: int = 0, scope: str = "", phrase: str = "",
                  title_filter: str = "", include_all: bool = False):
        from app.market import markets
        with engine.connect() as conn:
            available = profiles(conn)
            if scope not in ("search", "title", "role", "profile"):
                scope = "role" if profile else "search"
            groups, searches, titles, unnamed = markets(conn, available, profile, scope, phrase, title_filter, include_all)
            summary = one(conn, """
                SELECT count(*) AS total,count(*) FILTER(WHERE first_seen_at>=now()-interval '7 days') AS new,
                count(*) FILTER(WHERE published_at IS NULL) AS unpublished,
                count(*) FILTER(WHERE salary_from IS NULL AND salary_to IS NULL) AS no_salary FROM vacancies
                """)
            statuses = rows(conn, "SELECT availability_status,count(*) AS count FROM vacancies GROUP BY 1 ORDER BY 1")
            profs = rows(conn, """
                SELECT p.name,count(v.vacancy_id) AS count FROM search_profiles p
                LEFT JOIN vacancy_profiles v ON v.profile_id=p.id GROUP BY p.id ORDER BY p.id
                """)
            duplicates = rows(conn, """
                SELECT title,employer_name,area,array_agg(id ORDER BY id) AS ids FROM vacancies
                WHERE length(description)>60 GROUP BY title,employer_name,area,description
                HAVING count(*)>1 ORDER BY count(*) DESC
                """)
            stages = rows(conn, "SELECT stage,count(*) AS count FROM applications WHERE stage NOT IN ('NEW','SKIPPED') GROUP BY 1 ORDER BY 1")
            transitions = rows(conn, """
                SELECT details->>'from' AS source,details->>'to' AS target,count(*) AS count
                FROM application_events WHERE details->>'from'<>details->>'to'
                  AND details->>'to'<>'SKIPPED' GROUP BY 1,2 ORDER BY 3 DESC
                """)
        return page(request, "analytics.html", title="Аналитика", groups=groups, scope=scope, searches=searches,
                    titles=titles, unnamed=unnamed, title_filter=title_filter, phrase=phrase, include_all=include_all, available=available,
                    selected=profile, summary=summary, distribution=statuses,
                    profiles=profs, duplicates=duplicates, applications=stages, transitions=transitions)

    @app.post("/settings/preferences")
    async def set_options(request: Request):
        data = await form(request)
        def save():
            with engine.begin() as conn:
                weights = {key: max(0, min(100, int(data.get(key, default)))) for key, default in WEIGHTS.items()}
                if not sum(weights.values()):
                    raise ValueError("weights")
                thresholds = [int(data.get(f"threshold_{i}", value)) for i, value in enumerate(DEFAULT_THRESHOLDS)]
                if not 100 >= thresholds[0] > thresholds[1] > thresholds[2] >= 0:
                    raise ValueError("thresholds")
                set_preference(conn, "weights", weights)
                set_preference(conn, "thresholds", thresholds)
                set_preference(conn, "notifications", {
                    "threshold": min(100, max(0, int(data.get("notice_threshold", 70)))),
                    "per_hour": min(100, max(0, int(data.get("per_hour", 8)))),
                })
        await run_in_threadpool(save)
        return go("/settings")

    @app.post("/settings/diagnostics")
    async def diagnostics(request: Request):
        data = await form(request)
        if data.get("action") == "ollama":
            healthy = await run_in_threadpool(LLMProvider().health)
            return page(request, "result.html", title="Локальный ИИ",
                        message="Модель доступна" if healthy else "Модель не настроена или недоступна")
        cutoff = max(7, min(365, int(data.get("days", 30))))
        def cleanup():
            with engine.begin() as conn:
                for table in ("search_runs", "job_runs"):
                    query(conn, f"DELETE FROM {table} WHERE finished_at < now() - make_interval(days=>:days)", days=cutoff)
                query(conn, "DELETE FROM notifications WHERE seen_at < now() - make_interval(days=>:days)", days=cutoff)
        await run_in_threadpool(cleanup)
        return go("/settings")

    @app.post("/notifications/read")
    async def read_notifications(request: Request):
        await form(request)
        def save():
            with engine.begin() as conn:
                query(conn, "UPDATE notifications SET seen_at=now() WHERE seen_at IS NULL")
        await run_in_threadpool(save)
        return go("/")

