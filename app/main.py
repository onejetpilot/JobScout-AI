from collections import Counter
import hashlib
import hmac
import re
import secrets
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
from zoneinfo import ZoneInfo


from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app import agent_views, features, work, navigation
from app.talent import ALGORITHM, CRITERIA, DEFAULT_THRESHOLDS, WEIGHTS, active_versions, preferences, set_preference
from app.config import engine, settings
from app.db import digest, encode, one, query, rows
from app.description import description_blocks
from app.distance import route_url
from app.importer import delete_denied, ingest, update_card
from app.vacancy_text import parse_vacancy_text
from app.search_urls import search_url
from app.work_format import LABELS as FORMAT_LABELS, PATTERNS as FORMAT_PATTERNS
from app.sources import ManualSource, MAX_BYTES, canonical, is_search_link

ROOT = Path(__file__).parent
app = FastAPI(title="JobScout AI", docs_url=None, redoc_url=None, openapi_url=None, lifespan=work.lifespan)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
templates = Jinja2Templates(directory=ROOT / "templates")
HOSTS = {"localhost", "127.0.0.1", "testserver"}
MAX_BODY = 24_000_000
CSRF_KEY = secrets.token_bytes(32)
CSRF_TTL = 7200
STATUS = {"UNKNOWN": "Не проверена", "ACTIVE": "Активна", "ARCHIVED": "В архиве",
          "UNAVAILABLE": "Недоступна"}
STAGES = {"NEW": "Новая", "SKIPPED": "Решил не откликаться",
          "APPLIED": "Откликнулся", "INTERVIEW": "Собеседование",
          "REJECTED": "Отказ", "OFFER": "Оффер", "WITHDRAWN": "Отозван"}
COUNTS = {"new": "Новых", "processed": "Вакансий в импорте", "updated": "Обновлено",
          "pending": "На проверку", "duplicate": "Дубликатов", "errors": "Ошибок",
          "found": "Найдено", "pages": "Страниц", "skipped": "Пропущено", "rechecks": "Перепроверок",
          "audit_unknown": "Без сверки", "audit_mismatches": "Расхождений",
          "total_queries": "Всего запросов", "finished_queries": "Завершено запросов",
          "unchanged": "Без изменений", "merged": "Повторных публикаций"}
REPLY_TYPES = {"invitation": "Приглашение", "rejection": "Отказ", "message": "Сообщение"}
templates.env.globals.update(statuses=STATUS, stages=STAGES, counters=COUNTS, is_search_link=is_search_link, reply_types=REPLY_TYPES)


def local(value):
    return value.astimezone(ZoneInfo(settings.local_timezone)).strftime("%d.%m.%Y %H:%M") if value else "—"


templates.env.filters["local"] = local
templates.env.filters["route_url"] = route_url


def distance(card):
    if not card.get("commute_minutes"):
        return ""
    target = f"до ст. {card['distance_station']}" if card["distance_station"] else "до места работы"
    return f"≈ {card['commute_minutes']} мин на транспорте {target}"


templates.env.globals["distance"] = distance


def pay_label(card):
    low, high = card["salary_from"], card["salary_to"]
    if not (low or high):
        return ""
    def amount(n):
        return f"{n:,}".replace(",", " ")
    if low and high:
        label = amount(low) if low == high else f"{amount(low)} – {amount(high)}"
    else:
        label = ("от " if low else "до ") + amount(low or high)
    currency = "₽" if card["currency"] in ("RUR", "RUB") else card["currency"]
    return " ".join(filter(None, (label, currency, card.get("salary_period"))))


templates.env.filters["pay_label"] = pay_label


def city_label(value):
    return re.sub(r"[,\s]+-?\d{1,3}\.\d{3,}[,\s]+-?\d{1,3}\.\d{3,}.*$", "", value or "")


templates.env.filters["city_label"] = city_label


def new_csrf():
    payload = f"{int(time.time())}.{secrets.token_hex(24)}"
    signature = hmac.new(CSRF_KEY, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{signature}"


def valid_csrf(token):
    if not re.fullmatch(r"[0-9]{1,12}\.[a-f0-9]{48}\.[a-f0-9]{64}", token):
        return False
    payload, signature = token.rsplit(".", 1)
    expected = hmac.new(CSRF_KEY, payload.encode(), hashlib.sha256).hexdigest()
    age = time.time() - int(payload.split(".", 1)[0])
    return 0 <= age < CSRF_TTL and hmac.compare_digest(signature, expected)


@app.middleware("http")
async def local_only(request, call_next):
    if request.url.hostname not in HOSTS:
        return HTMLResponse("Откройте приложение через localhost.", 403)
    token = request.cookies.get("scout_csrf", "")
    fresh = not valid_csrf(token)
    request.state.csrf = new_csrf() if fresh else token
    if request.method == "POST":
        try:
            length = int(request.headers.get("content-length", "0"))
        except ValueError:
            return HTMLResponse("Неверный размер запроса.", 400)
        if length <= 0 or length > MAX_BODY:
            return HTMLResponse("Недопустимый размер запроса.", 413)
    response = await call_next(request)
    if fresh:
        response.set_cookie("scout_csrf", request.state.csrf, httponly=True, samesite="strict")
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ValueError)
async def bad_input(request, exc):
    return page(request, "message.html", status_code=400, title="Проверьте данные формы",
                message="Некоторые поля имеют неверный формат или превышают допустимый размер.")


async def form(request):
    data = await request.form(max_files=10, max_fields=100, max_part_size=MAX_BYTES)
    if not valid_csrf(str(data.get("csrf", ""))):
        raise HTTPException(403, "Форма устарела. Откройте настройки заново и повторите сохранение.")
    return data


def page(request, template, status_code=200, **context):
    return templates.TemplateResponse(request, template, {"csrf": request.state.csrf, **context},
                                      status_code=status_code)


def go(path):
    return RedirectResponse(path, 303)


def profiles(conn):
    return rows(conn, "SELECT * FROM search_profiles ORDER BY id")


@app.get("/health")
def health():
    try:
        with engine.connect() as conn:
            query(conn, "SELECT 1")
        return {"database": "ok"}
    except SQLAlchemyError:
        from fastapi.responses import JSONResponse
        return JSONResponse({"database": "unavailable"}, 503)


def dashboard_activity(conn):
    run = one(conn, """
        SELECT id,status,counters,started_at,error_summary,browser_retry_at,
               browser_cursor->'plan'->((browser_cursor->>'index')::int) AS current_query,
               jsonb_array_length(browser_cursor->'plan') AS planned,
               browser_cursor->>'url' AS current_url
        FROM search_runs WHERE adapter = 'hh_browser_search'
        ORDER BY (status='RUNNING') DESC,(status='QUEUED') DESC,id DESC LIMIT 1
    """)
    counts = run["counters"] if run else {}
    status = run["status"] if run else "NONE"
    busy = status in ("QUEUED", "RUNNING")
    item = (run["current_query"] or {}) if run else {}
    total = (run["planned"] or counts.get("total_queries", 0)) if run else 0
    done = counts.get("finished_queries", 0)
    labels = {"NONE": "Готов к запуску", "OK": "Завершён", "PARTIAL": "Есть расхождения",
              "RUNNING": "Идёт поиск", "QUEUED": "Идёт поиск" if item else "В очереди",
              "STOPPED": "Остановлен", "INTERRUPTED": "Прерван", "ERROR": "Ошибка",
              "BLOCKED": "Доступ ограничен", "UNAVAILABLE": "Недоступен", "RETRY": "Пауза"}
    detail = "Последний запуск · " + local(run["started_at"]) if run else "Поиск ещё не запускался"
    if busy and item:
        number = parse_qs(urlsplit(run["current_url"] or "").query).get("page", ["0"])[0]
        region = "Удалённо" if item.get("remote") else "Москва и МО"
        detail = f"«{item['phrase']}» · {region} · Страница {int(number)+1 if number.isdecimal() else 1}"
    elif busy:
        detail = "Подготовка запросов"
    elif status == "PARTIAL" and (counts.get("audit_mismatches") or counts.get("audit_unknown")):
        detail = local(run["started_at"])
        if counts.get("audit_mismatches"):
            detail += f" · Запросов с расхождениями: {counts['audit_mismatches']}"
        if counts.get("audit_unknown"):
            detail += f" · Без сверки: {counts['audit_unknown']}"
        if not counts.get("audit_mismatches"):
            labels["PARTIAL"] = "Неполная сверка"
    elif run and run["error_summary"]:
        detail = run["error_summary"]
        if run["browser_retry_at"] and run["browser_retry_at"] > datetime.now(UTC):
            detail += " До " + local(run["browser_retry_at"])
    return {"started": local(run["started_at"]) if run else "—", "found": counts.get("found", 0),
            "added": counts.get("new", 0), "known": counts.get("skipped", 0) + counts.get("updated", 0),
            "run_id": run["id"] if run else 0, "status": status, "busy": busy,
            "label": labels.get(status, "Ошибка"), "detail": detail, "done": done, "total": total,
            "percent": f"{done * 100 // total}%" if total else "—"}


def queue_status(conn):
    from app.hh_worker import INITIAL_LOAD_SQL, ELIGIBLE_CARD_SQL, SLOW_UNTIL_SQL, SEARCH_PENDING_SQL

    state = one(conn, f"""
        WITH pending AS (
          SELECT f.*,({ELIGIBLE_CARD_SQL}) AS due
          FROM vacancies v JOIN hh_detail_fetches f ON f.vacancy_id=v.id
          WHERE {INITIAL_LOAD_SQL} AND f.status IN ('RETRY','RUNNING','BLOCKED')
        ), block AS (
          SELECT * FROM (
            SELECT next_retry_at AS until_time,message FROM hh_detail_fetches WHERE status='BLOCKED'
            UNION ALL SELECT browser_retry_at,error_summary FROM search_runs
              WHERE status='BLOCKED' AND adapter='hh_browser_search'
          ) restrictions WHERE until_time>now() ORDER BY until_time DESC LIMIT 1
        )
        SELECT
          (SELECT count(*) FROM vacancies WHERE first_seen_at>now()-interval '10 minutes') AS recent,
          (SELECT max(first_seen_at) FROM vacancies) AS last_ok,
          (SELECT count(*) FROM pending WHERE status='RUNNING' AND NOT due) AS running,
          (SELECT count(*) FROM pending WHERE attempts>0 AND status<>'RUNNING') AS retries,
          (SELECT min(next_retry_at) FROM pending WHERE next_retry_at>now()) AS next_try,
          EXISTS(SELECT FROM pending WHERE due) AS due,
          {SEARCH_PENDING_SQL} AS searching,
          (SELECT count(*) FROM pending) AS pending_count,
          (SELECT deadline FROM (SELECT ({SLOW_UNTIL_SQL}) AS deadline) t WHERE deadline>now()) AS slow_until,
          (SELECT until_time FROM block) AS blocked,
          (SELECT message FROM block) AS block_reason,
          (SELECT updated_at+interval '5 minutes' FROM app_settings WHERE key='hh_network_failures'
             AND value='3'::jsonb AND updated_at>now()-interval '5 minutes') AS cooling,
          (SELECT message FROM pending WHERE message IS NOT NULL ORDER BY started_at DESC LIMIT 1) AS reason
        """)
    options = preferences(conn, "hh_browser_options", {})
    automatic = bool(options.get("auto_details"))
    enabled = settings.run_scheduler and settings.hh_browser_allowed
    reason = ""
    if not enabled:
        label = "Фоновая загрузка выключена"
    elif state["blocked"]:
        until = state["blocked"].astimezone(ZoneInfo(settings.local_timezone)).strftime("%d.%m %H:%M:%S")
        label = ("Загрузка приостановлена" if options.get("paused") else "Пауза запросов к HH до " + until)
        reason = state["block_reason"] or "HH ограничил доступ."
        if options.get("paused"):
            reason += " Пауза до " + until
    elif options.get("paused"):
        label = "Загрузка приостановлена"
    elif state["cooling"]:
        label = "Сетевая пауза до " + local(state["cooling"])
        reason = state["reason"] or "Три ошибки подключения подряд."
    elif state["running"]:
        label = "Проверяем карточку на HH"
    elif state["slow_until"] and (state["searching"] or (automatic and state["due"])):
        label = "Восстановление после 403 · запрос с " + state["slow_until"].astimezone(
            ZoneInfo(settings.local_timezone)).strftime("%H:%M:%S")
        reason = "Интервал сокращается после каждых двух успешных загрузок."
    elif state["searching"]:
        label = "Поиск HH · собираем вакансии"
        reason = "После поиска проверим вакансии с неизвестным статусом по одной каждые 10 секунд." if automatic else "Описания загружаются при открытии карточек."
    elif not automatic:
        label = "Описания загружаются при открытии карточек"
    elif state["due"]:
        label = "Фоновая проверка · 1 карточка в 10 секунд"
    elif state["next_try"]:
        label = "Следующая попытка · " + local(state["next_try"])
    else:
        label = "Новых ссылок в очереди нет"
    return {"queue_label":label, "last_ok":local(state["last_ok"]), "recent":state["recent"],
            "pending_count":state["pending_count"],
            "auto_details":automatic, "check_enabled":enabled, "check_waiting":bool(state["blocked"] or state["cooling"]
                or ((state["searching"] or (automatic and state["due"])) and state["slow_until"])),
            "check_running":bool(state["running"]), "check_due":state["due"],
            "updated_time":datetime.now(ZoneInfo(settings.local_timezone)).strftime("%H:%M:%S"),
            "retries":state["retries"], "reason":reason}


def dashboard_stats(conn):
    stats = one(conn, """
        SELECT count(*) AS total, count(*) FILTER (WHERE first_seen_at >= now()-interval '7 days') AS new,
        count(*) FILTER (WHERE availability_status='ACTIVE') AS active,
        count(*) FILTER (WHERE availability_status='UNKNOWN') AS unknown,
        count(*) FILTER (WHERE completeness='full') AS described,
        count(*) FILTER (WHERE availability_status IN ('ARCHIVED','UNAVAILABLE')) AS archived,
        count(*) FILTER (WHERE availability_status IN ('ACTIVE','UNKNOWN') AND nullif(trim(description),'') IS NULL) AS missing,
        (SELECT count(*) FROM hh_detail_fetches WHERE initial_load AND status IN ('BLOCKED','UNAVAILABLE')) AS failures
        FROM vacancies
        """)
    analysis = one(conn, """
        WITH latest AS (
            SELECT max(rv.id) AS id FROM resume_versions rv JOIN resumes r ON r.id=rv.resume_id
            WHERE r.archived_at IS NULL GROUP BY r.id
        ), eligible AS (
            SELECT v.id,greatest(v.updated_at,w.updated_at,model.updated_at) AS since
            FROM vacancies v
            LEFT JOIN app_settings w ON w.key='weights'
            LEFT JOIN app_settings model ON model.key='auto_match_model'
            WHERE (v.compare_selected OR v.availability_status='ACTIVE') AND length(trim(coalesce(nullif(v.description,''),v.snippet,'')))>=40
              AND v.availability_status NOT IN ('ARCHIVED','UNAVAILABLE')
              AND NOT EXISTS (SELECT FROM applications ap WHERE ap.vacancy_id=v.id AND (ap.hidden OR ap.stage='SKIPPED'))
        ), done AS (
            SELECT DISTINCT m.vacancy_id,m.resume_version_id
            FROM vacancy_matches m JOIN eligible v ON v.id=m.vacancy_id
            JOIN latest ON latest.id=m.resume_version_id
            WHERE m.algorithm_version=:algorithm AND m.model_id=:model AND m.analysis IS NOT NULL
              AND m.created_at>=v.since
        )
        SELECT (SELECT count(*) FROM vacancies WHERE compare_selected) AS selected_count,
               (SELECT count(*) FROM latest) AS resume_count,
               (SELECT count(*) FROM latest)*(SELECT count(*) FROM eligible) AS analysis_total,
               count(*) AS analysis_done, count(DISTINCT vacancy_id) AS analyzed FROM done
        """, algorithm=ALGORITHM, model=settings.ollama_model)
    remaining = analysis["analysis_total"] - analysis["analysis_done"]
    if not analysis["resume_count"]:
        label = "Добавьте резюме для анализа"
    elif not analysis["analysis_total"]:
        label = "Нет доступных вакансий с описанием"
    elif not remaining:
        label = "Все сравнения завершены"
    elif not settings.run_scheduler or not settings.ollama_model or not preferences(conn, "hh_browser_options", {}).get("auto_analysis", True):
        label = "Автоматический анализ выключен"
    else:
        label = "Осталось сравнений · " + str(remaining)
    sweep = preferences(conn, work.SWEEP, {})
    if sweep.get("ids") and sweep.get("model") == settings.ollama_model:
        analysis = dict(analysis, analysis_total=sweep["total"], analysis_done=sweep["index"])
        label = "Разовый пересчёт всей базы · осталось " + str(sweep["total"] - sweep["index"])
        if not preferences(conn, "hh_browser_options", {}).get("auto_analysis", True):
            label += " · приостановлен"
        if sweep["failed"]:
            label += " · ошибок ИИ " + str(sweep["failed"])
    stats = dict(stats, **analysis, analysis_label=label)
    checked = stats["described"]
    return dict(stats, checked=checked, **queue_status(conn))


@app.post("/checks/start")
async def start_checks(request: Request):
    from app.hh_worker import resume_checks
    await form(request)

    def resume():
        with engine.begin() as conn:
            if not settings.run_scheduler or not settings.hh_browser_allowed:
                return "Загрузка выключена в настройках приложения.", False
            recovered = resume_checks(conn)
            state = queue_status(conn)
            if state.get("auto_details") is False:
                return "Описания загружаются при открытии карточек.", False
            if state["check_waiting"]:
                return "Новые ссылки будут загружены после паузы.", False
            if state["check_running"]:
                return "Загрузка уже идёт.", False
            if not state["check_due"]:
                return state["queue_label"], False
            return ("Запуск запрошен." + (f" Возвращено в очередь · {recovered}" if recovered else "")), True

    message, wake = await run_in_threadpool(resume)
    if wake and hasattr(request.app.state, "check_wake"):
        request.app.state.check_wake.set()
    if request.headers.get("accept") == "application/json":
        return {"message": message}
    return go("/")


def dashboard_days(conn):
    return [dict(day=r["day"].strftime("%d.%m"), amount=r["amount"]) for r in rows(conn, """
        WITH days AS (SELECT (now() AT TIME ZONE :zone)::date - n AS day FROM generate_series(0,6) AS n)
        SELECT d.day,count(v.id) AS amount FROM days d LEFT JOIN vacancies v
          ON v.first_seen_at >= (d.day::timestamp AT TIME ZONE :zone)
         AND v.first_seen_at < ((d.day+1)::timestamp AT TIME ZONE :zone)
        GROUP BY d.day ORDER BY d.day
    """, zone=settings.local_timezone)]


@app.get("/api/dashboard/activity")
def get_dashboard_activity(request: Request, run_id: int = -1, status: str = ""):
    from fastapi.responses import JSONResponse
    with engine.connect() as conn:
        activity = dashboard_activity(conn)
        stats = dashboard_stats(conn)
        daily = dashboard_days(conn)
    if activity["run_id"] == run_id and activity["status"] == status and status not in ("RUNNING", "QUEUED"):
        activity = None
    return JSONResponse({"activity": activity, "daily": daily, "stats": dict(stats), "csrf":request.state.csrf}, headers={"Cache-Control": "no-store"})


@app.get("/")
def home(request: Request):
    with engine.connect() as conn:
        stats = dashboard_stats(conn)
        daily = dashboard_days(conn)
        backups = {r["key"]: r["updated_at"] for r in rows(conn,
            "SELECT key,updated_at FROM app_settings WHERE key IN ('daily_backup','verified_backup')")}
        options = preferences(conn, "hh_browser_options", {})
        worker_names = {"tick_resume_suggestions":"резюме", "tick_analysis":"ИИ", "tick_rule_matches":"оценки",
                        "tick_notifications":"уведомления",
                        "tick_agent_search":"поиск HH", "tick_hh_details":"карточки HH"}
        failed = [worker_names.get(name, name) for name, state in work.worker_state.copy().items()
                  if not state["ok"] or (datetime.now(UTC)-state["at"]).total_seconds() > 300]

        activity = dashboard_activity(conn)
    return page(request, "home.html", title="Главная", stats=stats, activity=activity, daily=daily,
                backups=backups, failed=failed, options=options,
                model=settings.ollama_model, browser=settings.hh_browser_allowed)


def filter_vacancies(params, archive=False, applications=False):
    clauses, values = [], {}
    if params.get("compare") == "yes":
        clauses.append("v.compare_selected")
    if archive:
        clauses.append("v.availability_status IN ('ARCHIVED','UNAVAILABLE')")
    elif not applications and params.get("status") != "UNAVAILABLE":
        clauses.append("v.availability_status <> 'UNAVAILABLE'")
        if params.get("status") != "ARCHIVED":
            clauses.append("v.availability_status <> 'ARCHIVED'")
    if applications:
        clauses.append("(a.stage <> 'NEW' OR a.favorite)")
    elif not archive and not params.get("stage") and params.get("hidden") != "yes":
        clauses.append("a.stage IS DISTINCT FROM 'SKIPPED'")
    run_id = params.get("run", "")
    if re.fullmatch(r"[0-9]{1,18}", str(run_id)):
        clauses.append("""EXISTS (
            SELECT 1 FROM browser_search_hits hit JOIN vacancy_publications p ON p.external_id=hit.external_id
            WHERE hit.run_id=:run AND p.vacancy_id=v.id
        )""")
        values["run"] = int(run_id)
    work_format = params.get("work_format", "")
    effective = """coalesce(nullif(trim(replace(v.work_format,chr(160),' ')),''),
                  CASE WHEN v.remote_hit THEN 'Удалённо' ELSE v.inferred_format END)"""
    if work_format in FORMAT_PATTERNS:
        clauses.append(effective + " ~* :format_pattern")
        values["format_pattern"] = FORMAT_PATTERNS[work_format]
    elif work_format == "unknown":
        clauses.append(effective + " IS NULL")
    if params.get("q"):
        clauses.append("concat_ws(' ',v.title,v.employer_name,v.area,v.work_address,v.description) ILIKE :search")
        values["search"] = f"%{params['q'][:200]}%"
    for param, field, valid in (("status", "v.availability_status", STATUS),
                                ("stage", "coalesce(a.stage,'NEW')", STAGES)):
        if params.get(param) in valid:
            clauses.append(field + f"=:{param}")
            values[param] = params[param]
    if params.get("profile") == "none" or re.fullmatch(r"[1-9][0-9]{0,8}", str(params.get("profile"))):
        profile = params["profile"]
        if profile == "none":
            clauses.append("NOT EXISTS (SELECT 1 FROM vacancy_profiles p WHERE p.vacancy_id=v.id)")
        else:
            clauses.append("EXISTS (SELECT 1 FROM vacancy_profiles p WHERE p.vacancy_id=v.id AND p.profile_id=:profile)")
            values["profile"] = int(profile)
    if params.get("age") == "week":
        clauses.append("v.first_seen_at >= now()-interval '7 days'")
    elif params.get("age") == "stale":
        clauses.append("published_at < now()-interval '30 days'")
    elif params.get("age") == "unknown":
        clauses.append("published_at IS NULL")
    if str(params.get("salary", "")).isdigit() and len(params["salary"]) <= 12:
        clauses.append("((currency='RUB' AND coalesce(salary_to,salary_from)>=:salary) OR salary_from IS NULL AND salary_to IS NULL)")
        values["salary"] = int(params["salary"])
    if params.get("hidden") != "yes":
        clauses.append("NOT coalesce(a.hidden,false)")
    if params.get("commute") in ("30","45","60","75","90","120"):
        clauses.append("v.commute_minutes <= :commute")
        values["commute"] = int(params["commute"])
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), values


LIST_SQL = """
 SELECT v.*, a.stage, a.favorite, a.hidden, a.notes,
 ARRAY(SELECT p.name FROM vacancy_profiles vp JOIN search_profiles p ON vp.profile_id=p.id
       WHERE vp.vacancy_id=v.id ORDER BY p.id) AS profile_names
 FROM vacancies v LEFT JOIN applications a ON v.id=a.vacancy_id
"""
ORDER = {"new": "v.first_seen_at DESC", "checked": "v.last_checked_at DESC NULLS LAST",
         "commute": "v.commute_minutes ASC NULLS LAST, v.first_seen_at DESC",
         "salary": "CASE WHEN v.currency='RUB' THEN coalesce(salary_to,salary_from) END DESC NULLS LAST"}


ID_SQL = "SELECT v.id FROM vacancies v LEFT JOIN applications a ON v.id=a.vacancy_id "


def card_navigation(conn, vacancy_id, key):
    snapshot = navigation.recall(key)
    if not snapshot:
        # Direct links use the last filters saved for the vacancies table.
        filters = preferences(conn, "filters:/vacancies", {})
        criteria, values = filter_vacancies(filters)
        join, order, _ = features.list_order(conn, filters, criteria, values, ORDER)
        ids = query(conn, ID_SQL + join + criteria + f" ORDER BY {order}, v.id DESC", **values).scalars().all()
        key = navigation.remember(ids, "/vacancies", filters)
    else:
        ids, path, filters = snapshot
        criteria, values = filter_vacancies(filters, path == "/archive", path == "/applications")
    if vacancy_id not in ids:
        return "", None
    index = ids.index(vacancy_id) + 1
    # Continue below the original row even if the current card no longer matches.
    # Ignore deleted records and decisions made in another tab.
    while index < len(ids):
        batch = ids[index:index+30]
        present = set(query(conn, ID_SQL + criteria + (" AND " if criteria else " WHERE ")
                            + "v.id=ANY(:batch)", batch=batch, **values).scalars())
        for candidate in batch:
            if candidate in present:
                return key, navigation.card_url(candidate, key)
        index += len(batch)
    return key, None


@app.get("/vacancies")
@app.get("/archive")
@app.get("/applications")
def vacancy_list(request: Request):
    path = request.url.path
    archive, applications = path == "/archive", path == "/applications"
    params = dict(request.query_params)
    preview = path == "/vacancies" and params.get("ui") == "preview"
    if preview:
        params = {"ui": "preview"} if params.get("reset") == "1" else {"ui": "preview", **params}
    key = "filters:" + path
    with engine.begin() as conn:
        if params.get("reset") == "1":
            set_preference(conn, key, {})
            return go(path)
        saved = preferences(conn, key, {})
        if not params and saved:
            return go(path + "?" + urlencode(saved))
        if not preview and any(k not in ("page",) for k in params):
            set_preference(conn, key, {k: v[:200] for k, v in params.items()
                                      if k in ("q","profile","stage","status","age","salary","sort","hidden","compare","work_format","commute") and v})
        contacts = rows(conn, """
            SELECT a.next_contact_at,a.interview_step,v.title,v.id FROM applications a
            JOIN vacancies v ON v.id=a.vacancy_id WHERE a.next_contact_at IS NOT NULL
            AND a.stage IN ('APPLIED','INTERVIEW','OFFER') ORDER BY a.next_contact_at LIMIT 20
            """) if applications else []
    criteria, values = filter_vacancies(params, archive, applications)
    number = max(1, min(100000, int(params.get("page") or 1)))
    with engine.connect() as conn:
        join, order, matches_by_id = features.list_order(conn, params, criteria, values, ORDER)
        ids = query(conn, ID_SQL + join + criteria + f" ORDER BY {order}, v.id DESC",
                    **values).scalars().all()
        number = min(number, max(1, (len(ids)+29)//30))
        start = (number-1)*30
        visible = ids[start:start+31]
        cards = rows(conn, LIST_SQL + """
            WHERE v.id=ANY(:visible) ORDER BY array_position(CAST(:visible AS bigint[]),v.id)
            """, visible=visible) if visible else []
        if matches_by_id is None:
            matches_by_id = {m["vacancy_id"]:m for m in features.current_recommendations(conn, limit=None, selected_only=False,
                               ids=[card["id"] for card in cards])} if cards else {}
        resume_names = {v["id"]:v["name"] for v in active_versions(conn)}
        available_profiles = profiles(conn)
    title = "Архив" if archive else "Отклики" if applications else "Вакансии"
    filters = {k: v for k, v in params.items() if k != "page"}
    nav = navigation.remember(ids, path, filters) if cards else ""
    return page(request, "vacancies.html", total=len(ids),
                matches_by_id=matches_by_id, title=title, cards=cards[:30], profiles=available_profiles,
                nav=nav,
                filters=filters, query=urlencode(filters), number=number, has_next=len(cards) > 30, path=path,
                exports=True, contacts=contacts, search_run=values.get("run"), resume_names=resume_names,
                work_formats=FORMAT_LABELS)


def vacancy(conn, vacancy_id, lock=False):
    record = one(conn, "SELECT * FROM vacancies WHERE id=:id" + (" FOR UPDATE" if lock else ""), id=vacancy_id)
    if record is None:
        raise HTTPException(404, "Вакансия не найдена.")
    return record


@app.get("/vacancies/{vacancy_id}")
def detail(request: Request, vacancy_id: int):
    with engine.connect() as conn:
        card = vacancy(conn, vacancy_id)
        nav, next_url = card_navigation(conn, vacancy_id, request.query_params.get("nav"))
        auto_details = preferences(conn, "hh_browser_options", {}).get("auto_details", False)
        application = one(conn, "SELECT * FROM applications WHERE vacancy_id=:id", id=vacancy_id)
        events = rows(conn, "SELECT * FROM application_events WHERE vacancy_id=:id ORDER BY id DESC", id=vacancy_id)
        history = rows(conn, "SELECT * FROM vacancy_observations WHERE vacancy_id=:id ORDER BY id DESC", id=vacancy_id)
        selected = rows(conn, "SELECT profile_id FROM vacancy_profiles WHERE vacancy_id=:id", id=vacancy_id)
        detail_fetch = one(conn, "SELECT * FROM hh_detail_fetches WHERE initial_load AND vacancy_id=:id AND external_id=:external",
                           id=vacancy_id, external=card["external_id"])
        publications = rows(conn, "SELECT * FROM vacancy_publications WHERE vacancy_id=:id ORDER BY first_seen_at DESC", id=vacancy_id)
        replies = rows(conn, "SELECT * FROM employer_replies WHERE vacancy_id=:id ORDER BY id DESC LIMIT 10", id=vacancy_id)
        available_profiles = profiles(conn)
        potential_duplicates = rows(conn, """
            SELECT id,external_id FROM vacancies WHERE id<>:id AND lower(title)=lower(:title)
            AND lower(employer_name)=lower(:employer)
            AND lower(area) IS NOT DISTINCT FROM lower(:area) ORDER BY id DESC LIMIT 5
            """, id=vacancy_id, title=card["title"], employer=card["employer_name"], area=card["area"])
        versions = active_versions(conn)
        matches = features.actual_matches(conn, card, versions)
        historical_resume = work.resume_version(conn, application["resume_version_id"]) if application and application["resume_version_id"] else None
        if historical_resume and all(v["id"] != historical_resume["id"] for v in versions):
            versions.append(historical_resume)
    return page(request, "detail.html", title=card["title"] or f"Вакансия HH №{card['external_id']}",
                nav=nav, next_url=next_url,
                card=card, application=application, history=history, events=events,
                profiles=available_profiles, selected=[row["profile_id"] for row in selected], match_ready=True,
                application_ready=True, versions=versions, matches=matches, replies=replies, publications=publications, detail_fetch=detail_fetch if auto_details else None, fetch_enabled=settings.hh_browser_allowed and auto_details,
                criteria=CRITERIA, description_parts=description_blocks(card["description"] or card["snippet"]),
                model=settings.ollama_model, local_input=local_input, potential_duplicates=potential_duplicates,
                stale=bool(card["published_at"] and (datetime.now(UTC)-card["published_at"]).days > 30))


@app.post("/vacancies/{vacancy_id}")
async def edit_card(request: Request, vacancy_id: int):
    data = await form(request)
    def save():
        with engine.begin() as conn:
            record = vacancy(conn, vacancy_id, lock=True)
            values = {key: (data.get(key, "")[:40000 if key == "description" else 500].strip() or None)
                      for key in ("title", "employer_name", "area", "description", "currency", "work_format", "work_address", "experience")
                      if key in data and (data[key] or record[key] is not None)}
            for key in ("salary_from", "salary_to"):
                if key in data and (data[key] or record[key] is not None):
                    amount = int(data[key]) if data[key] else None
                    if amount is not None and not 0 <= amount < 10**12:
                        raise ValueError("salary")
                    values[key] = amount
            if data.get("published_at") or record["published_at"]:
                values["published_at"] = (
                    datetime.fromisoformat(data["published_at"]).replace(tzinfo=ZoneInfo(settings.local_timezone))
                    if data.get("published_at") else None
                )
            if "salary_gross" in data:
                values["salary_gross"] = {"yes": True, "no": False}.get(data["salary_gross"])
            if "skills" in data:
                values["skills"] = [p.strip()[:100] for p in data["skills"].split(",") if p.strip()][:100]
            changes = {key: value for key, value in values.items() if value != record[key]}
            record = update_card(conn, record, changes, manual=True)
            if "published_at" in changes:
                query(conn, "UPDATE vacancy_publications SET published_at=:date WHERE external_id=:external",
                      date=record["published_at"], external=record["external_id"])
            if data.get("priority") in ("0","1","2","3"):
                query(conn, "UPDATE vacancies SET priority=:value WHERE id=:id", value=int(data["priority"]), id=vacancy_id)
            if data.get("availability") in STATUS:
                status = data["availability"]
                query(conn, """
                    UPDATE vacancies SET availability_status=:status,
                    last_checked_at=CASE WHEN :status='UNKNOWN' THEN last_checked_at ELSE now() END,
                    status_reason='Подтверждено пользователем', status_observed_at=now(),
                    archived_at=CASE WHEN :status IN ('ARCHIVED','UNAVAILABLE') THEN coalesce(archived_at,now()) END
                    WHERE id=:id
                    """, status=status, id=vacancy_id)
                if status == "UNKNOWN" and record["availability_status"] != "UNKNOWN":
                    query(conn, """INSERT INTO hh_detail_fetches(vacancy_id,external_id,status,initial_load,next_retry_at)
                          SELECT id,external_id,'RETRY',true,now() FROM vacancies WHERE id=:id AND source_platform='hh'
                          ON CONFLICT(vacancy_id) DO UPDATE SET initial_load=true,status_only=false,
                          external_id=excluded.external_id,status='RETRY',next_retry_at=now(),attempts=0,message=NULL
                          WHERE hh_detail_fetches.status NOT IN ('RUNNING','BLOCKED')""",id=vacancy_id)
            if "classification" in data:
                desired = {p["id"] for p in profiles(conn) if str(p["id"]) in data.getlist("profile")}
                current = {row["profile_id"] for row in rows(conn,
                    "SELECT profile_id FROM vacancy_profiles WHERE vacancy_id=:id", id=vacancy_id)}
                if desired == current and not data.get("confirm_classification"):
                    return
                query(conn, "UPDATE vacancies SET classification_confirmed=true WHERE id=:id", id=vacancy_id)
                query(conn, "DELETE FROM vacancy_profiles WHERE vacancy_id=:id", id=vacancy_id)
                for profile_id in desired:
                    query(conn, "INSERT INTO vacancy_profiles(vacancy_id,profile_id) VALUES (:id,:profile)",
                          id=vacancy_id, profile=profile_id)
    await run_in_threadpool(save)
    return go(navigation.card_url(vacancy_id, data.get("nav")))


def local_input(value):
    return value.astimezone(ZoneInfo(settings.local_timezone)).strftime("%Y-%m-%dT%H:%M") if value else ""


@app.get("/board")
def board(request: Request, stage: str = "", q: str = "", number: int = 1):
    stage = stage if stage in STAGES else ""
    q = q.strip()[:200]
    with engine.connect() as conn:
        cards = rows(conn, """
            SELECT v.id,v.title,v.employer_name,v.area,v.canonical_url,a.stage,a.next_contact_at,
                   a.interview_step,a.applied_at,left(a.notes,140) AS notes
            FROM applications a JOIN vacancies v ON v.id=a.vacancy_id
            WHERE NOT a.hidden AND (a.favorite OR a.stage<>'NEW')
              AND strpos(lower(concat_ws(' ',v.title,v.employer_name)),lower(:q))>0
            ORDER BY a.next_contact_at NULLS LAST,a.updated_at DESC,v.id DESC
            """, q=q)
    counts = Counter(card["stage"] for card in cards)
    total = len(cards)
    if stage:
        cards = [card for card in cards if card["stage"] == stage]
    number = max(1, min(number, (len(cards)+49)//50))
    start = (number-1)*50
    back = urlencode({"q":q, "stage":stage, "number":number})
    return page(request, "board.html", title="Отклики", cards=cards[start:start+50], counts=counts,
                total=total, stage=stage, q=q, back=back, number=number, has_next=len(cards)>start+50)


@app.post("/vacancies/{vacancy_id}/application")
async def edit_application(request: Request, vacancy_id: int):
    data = await form(request)
    def save():
        with engine.begin() as conn:
            vacancy(conn, vacancy_id, lock=True)
            before = one(conn, "SELECT * FROM applications WHERE vacancy_id=:id", id=vacancy_id)
            if data.get("quick") == "skip":
                current = before["stage"] if before else "NEW"
                if (current, data.get("stage")) not in (("NEW", "SKIPPED"), ("SKIPPED", "NEW")):
                    raise HTTPException(409, "Этап уже изменился. Обновите страницу.")
            if data.get("view") == "board":
                if not before or before["stage"] != data.get("previous"):
                    raise HTTPException(409, "Этап уже изменился. Обновите доску.")
            updates = dict(before or {"stage": "NEW", "favorite": False, "hidden": False, "notes": None})
            stage = data.get("stage")
            if stage in STAGES:
                updates["stage"] = stage
                if data.get("view") == "board" and stage == "NEW":
                    updates["favorite"] = True
            for flag in ("favorite", "hidden"):
                if flag in data:
                    updates[flag] = data[flag] == "yes"
            if "notes" in data:
                updates["notes"] = data["notes"][:10000].strip()
            extra = ("resume_version_id","interview_step","next_contact_at","rejection_reason","applied_at")
            for key in extra:
                updates.setdefault(key, None)
                if key not in data:
                    continue
                value = data[key].strip()
                if key.endswith("_id"):
                    updates[key] = int(value) if value else None
                elif key.endswith("_at"):
                    updates[key] = datetime.fromisoformat(value).replace(tzinfo=ZoneInfo(settings.local_timezone)) if value else None
                else:
                    updates[key] = value[:1000] or None
            if updates["resume_version_id"] and not work.resume_version(conn, updates["resume_version_id"]):
                raise ValueError("resume")
            if updates["stage"] == "SKIPPED":
                updates["applied_at"] = None
            elif updates["stage"] == "APPLIED" and not updates["applied_at"]:
                updates["applied_at"] = datetime.now(UTC)
            fields = ("stage", "favorite", "hidden", "notes") + extra
            if before and all(before[k] == updates[k] for k in fields):
                return
            columns = ",".join(fields)
            parameters = ",".join(":" + k for k in fields)
            assignments = ",".join(f"{k}=EXCLUDED.{k}" for k in fields)
            query(conn, f"""
                INSERT INTO applications(vacancy_id,{columns}) VALUES (:id,{parameters})
                ON CONFLICT(vacancy_id) DO UPDATE SET {assignments},updated_at=now()
                """, id=vacancy_id, **{k: updates[k] for k in fields})
            query(conn, "INSERT INTO application_events(vacancy_id,details) VALUES (:id,CAST(:details AS jsonb))",
                  id=vacancy_id, details=encode({"from": before["stage"] if before else "NEW",
                                                 "to": updates["stage"], "favorite": updates["favorite"],
                                                 "hidden": updates["hidden"], "notes": updates["notes"],
                                                 "fields": {k: updates[k] for k in extra}}))
    await run_in_threadpool(save)
    back = data.get("back", "")
    if data.get("view") == "list" and back.startswith(("/vacancies?", "/archive?", "/applications?")):
        return go(back)
    if data.get("view") == "board":
        return go(back if back.startswith("/board?") else "/board")
    return go(navigation.card_url(vacancy_id, data.get("nav")))


@app.get("/api/open-card")
def open_token(request: Request):
    return {"csrf": request.state.csrf}


@app.post("/api/open-card")
async def open_card(request: Request):
    from app.hh_details import parse_page, HhDetailError
    data = await form(request)
    link = canonical(data.get("url",""))
    denied = (data.get("state") == "UNAVAILABLE" and not data.get("html")
              and data.get("denial") == "Вам недоступна эта вакансия.")
    archive_only = (data.get("state") == "ARCHIVED" and not data.get("html")
                    and data.get("archive_marker") in ("vacancy-archived", "vacancy-restricted"))
    if not link or (not denied and not archive_only and not data.get("html")):
        raise HTTPException(400, "Нужна открытая вакансия HH.")
    ext, url = link
    def save():
        try:
            fields = {} if denied or archive_only else parse_page(data["html"], ext)
        except HhDetailError:
            raise HTTPException(422, "Описание вакансии недоступно.")
        card = dict(fields, external_id=ext, canonical_url=url)
        with engine.begin() as conn:
            query(conn,"SELECT pg_advisory_xact_lock(624015579)")
            existing = one(conn,"SELECT id FROM vacancies WHERE source_platform='hh' AND external_id=:ext FOR UPDATE",ext=ext)
            if not existing:
                raise HTTPException(404,"Вакансия не найдена в JobScout.")
            if denied:
                delete_denied(conn, existing["id"], ext)
                return {"deleted": True}
            if not archive_only:
                result = ingest(conn,"hh_open",digest([existing["id"],card]),[card],[])
                if result.get("excluded"):
                    return {"deleted": True}
                if result["duplicate"] and ("salary_from" in fields or "salary_to" in fields):
                    record = vacancy(conn, existing["id"], lock=True)
                    update_card(conn, record, {k:v for k,v in fields.items() if k.startswith("salary_") or k=="currency"},
                                refresh_description=True)
            query(conn,"UPDATE hh_detail_fetches SET initial_load=false WHERE external_id=:ext",ext=ext)
            state = "ARCHIVED" if data.get("state") == "ARCHIVED" else "ACTIVE"
            query(conn,"""UPDATE vacancies SET availability_status=:state,
                   last_checked_at=now(),status_observed_at=now(),status_reason=:reason,
                   archived_at=CASE WHEN :state<>'ACTIVE' THEN coalesce(archived_at,now()) END
                   WHERE external_id=:ext AND source_platform='hh'""",state=state,ext=ext,
                  reason="HH ограничил доступ к вакансии" if archive_only and data.get("archive_marker") == "vacancy-restricted"
                  else "Открыто в браузере")
            current = one(conn,"""SELECT v.id,v.work_format,v.work_address,v.inferred_format,v.availability_status,
                v.work_lat,v.work_lng,v.distance_km,v.distance_station,v.commute_minutes
                FROM vacancy_publications p JOIN vacancies v ON v.id=p.vacancy_id WHERE p.external_id=:ext""",ext=ext)
            return dict(current, distance=distance(current), route_url=route_url(current))
    return await run_in_threadpool(save)


@app.get("/import")
def import_page(request: Request, vacancy: int | None = None):
    with engine.connect() as conn:
        target = one(conn, "SELECT id,canonical_url,title FROM vacancies WHERE id=:id", id=vacancy) if vacancy else None
        available_profiles = profiles(conn)
        pending = rows(conn, "SELECT * FROM pending_links WHERE resolved_at IS NULL ORDER BY id DESC LIMIT 50")
    return page(request, "import.html", title="Добавить описание" if target else "Импорт", profiles=available_profiles, pending=pending, target=target)


@app.post("/import")
async def import_items(request: Request):
    data = await form(request)
    supplied = data.get("input", "")
    parsed, failures = [], []
    if data.get("format") == "vacancy":
        link = data.get("vacancy_url", "")
        try:
            cards, pending_links = parse_vacancy_text(supplied, link)
        except ValueError:
            return page(request, "result.html", title="Проверьте текст вакансии",
                        message="Вставьте текст одной вакансии и её прямую ссылку HH. Если ссылка уже есть в тексте, отдельное поле можно оставить пустым.")
        parsed.append(("vacancy_text", digest([supplied, cards[0]["external_id"]]), cards, pending_links))
    elif supplied.strip():
        parsed.append(("manual", digest(supplied), *ManualSource.parse(supplied, data.get("format") == "html")))
    for upload in data.getlist("files"):
        if not isinstance(upload, UploadFile) or not upload.filename:
            continue
        raw = await upload.read(MAX_BYTES + 1)
        try:
            if len(raw) > MAX_BYTES:
                raise ValueError("file size")
            extension = Path(upload.filename).suffix.lower()
            if extension == ".csv":
                parsed.append(("csv", digest(raw.hex()), *ManualSource.csv(raw)))
            else:
                raise ValueError("file extension")
        except ValueError:
            failures.append(f"{Path(upload.filename).name[:100]} · проверьте размер, формат и кодировку.")
    if data.get("action") == "preview":
        return page(request, "result.html", title="Предпросмотр импорта",
                    preview=[card for *_, cards, pending in parsed for card in cards],
                    unresolved=[link for *_, pending in parsed for link in pending], failures=failures)
    def save():
        totals = {"errors": len(failures)}
        with engine.begin() as conn:
            selected = tuple(p["id"] for p in profiles(conn) if str(p["id"]) in data.getlist("profile"))
            for source, key, cards, pending in parsed:
                counts = ingest(conn, source, key, cards, pending, selected=selected)
                for field, value in counts.items():
                    totals[field] = totals.get(field, 0) + value
            query(conn, """
                INSERT INTO search_runs(adapter,finished_at,status,counters)
                VALUES ('local',now(),'OK',CAST(:counts AS jsonb))
                """, counts=encode(totals))
            ids = list({card["external_id"] for *_, cards, _pending in parsed for card in cards})
            saved = rows(conn, """
                SELECT DISTINCT v.id,v.external_id,v.title,v.completeness FROM vacancies v
                JOIN vacancy_publications p ON p.vacancy_id=v.id
                WHERE p.external_id=ANY(:ids) ORDER BY v.id DESC LIMIT 50
                """, ids=ids)
        return totals, saved
    totals, saved = await run_in_threadpool(save)
    return page(request, "result.html", title="Импорт завершён", totals=totals, saved=saved, failures=failures,
                unresolved=[link for *_, pending in parsed for link in pending])


@app.post("/import/resolve")
async def resolve(request: Request):
    from app.sources import canonical
    data = await form(request)
    result = canonical(data.get("url", ""))
    if not result:
        raise ValueError("link")
    def save():
        with engine.begin() as conn:
            pending = one(conn, "SELECT * FROM pending_links WHERE id=:id FOR UPDATE", id=int(data["id"]))
            if pending and not pending["resolved_at"]:
                external_id, url = result
                ingest(conn, "manual", f"resolve:{pending['id']}", [{"external_id": external_id, "canonical_url": url}], [])
                query(conn, "UPDATE pending_links SET resolved_at=now() WHERE id=:id", id=pending["id"])
    await run_in_threadpool(save)
    return go("/import")


@app.get("/profiles")
def profile_page(request: Request):
    with engine.connect() as conn:
        records = profiles(conn)
    return page(request, "profiles.html", title="Поиски", profiles=records, search_url=search_url)


@app.post("/profiles/{profile_id}")
async def edit_profile(request: Request, profile_id: int):
    data = await form(request)
    def lines(key):
        return [line.strip()[:200] for line in data.get(key, "").splitlines() if line.strip()][:60]
    cfg = {"exclusions": lines("exclusions")}
    cfg |= {name: data.get(name, "")[:100] for name in ("salary", "experience")}
    cfg["include_no_salary"] = "include_no_salary" in data
    cfg["days"] = min(30, max(1, int(data.get("days", 7))))
    def save():
        with engine.begin() as conn:
            query(conn, """
                UPDATE search_profiles SET name=:name,queries=CAST(:queries AS jsonb),
                filters=CAST(:filters AS jsonb),enabled=:enabled,updated_at=now() WHERE id=:id
                """, name=data["name"].strip()[:150], queries=encode(lines("queries")), filters=encode(cfg),
                  enabled="enabled" in data, id=profile_id)
    await run_in_threadpool(save)
    return go("/profiles")


@app.get("/settings")
def settings_page(request: Request):
    with engine.connect() as conn:
        runs = rows(conn, "SELECT * FROM search_runs WHERE adapter IN ('local','hh_browser_search') ORDER BY id DESC LIMIT 20")
        weights = preferences(conn, "weights", WEIGHTS)
        thresholds = preferences(conn, "thresholds", DEFAULT_THRESHOLDS)
        notifications = preferences(conn, "notifications", {"threshold": 70, "per_hour": 8})
    return page(request, "settings.html", title="Настройки и диагностика",
                runs=runs,
                weights=weights, thresholds=thresholds, preferences=notifications, criteria=CRITERIA,
                model=settings.ollama_model)


features.register(app, page, form, go, vacancy, profiles, LIST_SQL, filter_vacancies, ORDER)
agent_views.register(app, page, form, go, profiles)

