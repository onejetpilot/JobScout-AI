from fastapi import Request
from starlette.concurrency import run_in_threadpool

from app.config import engine, settings
from app.db import one, query, rows
from app.talent import preferences, set_preference


def register(app, page, form, go, profiles):
    @app.get("/browser-agent")
    def agent_page(request: Request):
        with engine.connect() as conn:
            config = preferences(conn, "hh_browser_options", {})
            runs = rows(conn, """
                SELECT *,coalesce(browser_retry_at>now(),false) AS cooldown FROM search_runs WHERE adapter IN ('hh_browser_demo','hh_browser_search')
                ORDER BY id DESC LIMIT 15
                """)
            available = profiles(conn)
            fetched = rows(conn, """
                SELECT f.*,v.title FROM hh_detail_fetches f JOIN vacancies v ON v.id=f.vacancy_id
                ORDER BY f.started_at DESC LIMIT 10
                """)
            analyzed = one(conn, """
                SELECT count(DISTINCT m.vacancy_id) AS total FROM vacancy_matches m
                JOIN vacancies v ON v.id=m.vacancy_id
                JOIN vacancy_observations o ON o.vacancy_id=m.vacancy_id
                WHERE o.source_adapter='hh_browser' AND m.analysis IS NOT NULL
                """)["total"]
        return page(request, "browser_agent.html", title="Поиск HH", config=config,
                    runs=runs, fetched=fetched, profiles=available, live=settings.hh_browser_allowed,
                    analyzed=analyzed, channel=settings.hh_browser_channel)

    @app.post("/browser-agent")
    async def agent_action(request: Request):
        data = await form(request)
        action = data.get("action")
        def save():
            if action not in ("save","stop","stop_run","resume","demo","search","refresh"):
                from fastapi import HTTPException
                raise HTTPException(400, "Неизвестное действие")
            with engine.begin() as conn:
                if action == "save":
                    set_preference(conn, "hh_browser_options", {
                        "schedule": data.get("schedule") == "yes" and settings.hh_browser_allowed,
                        "profiles": [p["id"] for p in profiles(conn) if str(p["id"]) in data.getlist("profile")],
                        "interval": min(1440, max(30, int(data.get("interval", 60)))),
                        "auto_analysis": data.get("auto_analysis") == "yes",
                        "auto_details": data.get("auto_details") == "yes",
                        "paused": preferences(conn, "hh_browser_options", {}).get("paused", False) and data.get("schedule") != "yes",
                    })
                elif action == "stop_run":
                    changed = query(conn, """
                        UPDATE search_runs SET status='STOPPED',finished_at=now()
                        WHERE id=:id AND adapter='hh_browser_search' AND status IN ('QUEUED','RUNNING')
                        """, id=int(data.get("run", 0))).rowcount
                    if not changed:
                        return "Этот запуск уже завершён."
                elif action == "stop":
                    config = preferences(conn, "hh_browser_options", {})
                    set_preference(conn, "hh_browser_options", config | {"schedule": False, "paused": True})
                    query(conn, """
                        UPDATE search_runs SET status='STOPPED',finished_at=now()
                        WHERE adapter IN ('hh_browser_demo','hh_browser_search') AND status IN ('QUEUED','RUNNING')
                        """)
                elif action == "resume":
                    if not settings.hh_browser_allowed:
                        return "Поиск на HH выключен."
                    run_id = int(data.get("run", 0))
                    query(conn, "SELECT pg_advisory_xact_lock(624015581)")
                    changed = query(conn, """
                        UPDATE search_runs r SET status='QUEUED',finished_at=NULL,error_summary=NULL
                        WHERE r.id=:id AND r.adapter='hh_browser_search' AND r.browser_cursor->>'scope'='moscow-remote-v2'
                          AND r.status IN ('BLOCKED','RETRY','INTERRUPTED','STOPPED','ERROR','UNAVAILABLE')
                          AND NOT EXISTS (SELECT 1 FROM search_runs s WHERE s.adapter='hh_browser_search'
                               AND (s.browser_retry_at>now() OR s.status IN ('QUEUED','RUNNING')))
                        """, id=run_id).rowcount
                    if not changed:
                        return "Поиск ещё выполняется или ожидает окончания паузы."
                    set_preference(conn, "hh_browser_options", preferences(conn, "hh_browser_options", {}) | {"paused": False})
                elif action in ("demo","search"):
                    if action == "search" and not settings.hh_browser_allowed:
                        return "Для поиска на HH нужен подтверждённый доступ. Локальная проверка доступна."
                    if action == "search" and one(conn, """
                        SELECT 1 AS waiting FROM search_runs WHERE adapter='hh_browser_search'
                        AND browser_retry_at>now()
                        UNION ALL SELECT 1 FROM hh_detail_fetches WHERE status='BLOCKED' AND next_retry_at>now()
                        LIMIT 1
                        """):
                        return "HH временно ограничил запросы. Дождитесь окончания паузы в журнале."
                    if action == "search":
                        set_preference(conn, "hh_browser_options", preferences(conn, "hh_browser_options", {}) | {"paused": False})
                    adapter = "hh_browser_demo" if action == "demo" else "hh_browser_search"
                    query(conn, "SELECT pg_advisory_xact_lock(624015581)")
                    query(conn, """
                        INSERT INTO search_runs(adapter,status) SELECT :adapter,'QUEUED'
                        WHERE NOT EXISTS(SELECT 1 FROM search_runs WHERE adapter=:adapter AND status IN ('QUEUED','RUNNING'))
                        """, adapter=adapter)
                elif action == "refresh":
                    if not settings.hh_browser_allowed:
                        return "Для обновления с HH нужен подтверждённый доступ."
                    from app.hh_worker import resume_checks
                    resume_checks(conn)
            return None
        result = await run_in_threadpool(save)
        if action in ("search", "stop_run") and request.headers.get("accept") == "application/json":
            return {"message": result or ""}
        if result:
            return page(request, "result.html", title="HH Browser Agent", message=result)
        return go("/" if data.get("origin") == "dashboard" else "/browser-agent")

