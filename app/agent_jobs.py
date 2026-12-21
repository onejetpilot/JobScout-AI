from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
from app.search_urls import search_url

from app.browser_agent import browser_session, demo_check, displayed_result_count, search_page
from app.config import engine, settings
from app.db import digest, encode, one, query, rows
from app.hh_details import HhDetailError
from app.hh_worker import DETAIL_LOCK, SLOW_UNTIL_SQL, after_forbidden, record_access, record_success
from app.importer import ingest
from app.talent import preferences, set_preference


def query_plan(profiles):
    return [{"profile": profile["id"], "phrase": phrase, "remote": remote,
             "url": search_url(phrase, profile["filters"], remote)}
            for profile in profiles for phrase in dict.fromkeys(profile["queries"]) if phrase.strip()
            for remote in (False, True)]


def page_signature(url):
    parsed = urlsplit(url)
    return digest([parsed.path.rstrip("/"), parse_qs(parsed.query)])


def audit_page(conn, run_id, index, links, reported, saved, finished):
    audits = saved.setdefault("audit", {})
    entry = audits.setdefault(str(index), {"reported": reported, "collected": 0})
    if entry["reported"] is None and reported is not None:
        entry["reported"] = reported
    if links:
        inserted = query(conn, """
            INSERT INTO browser_query_hits(run_id,query_index,external_id)
            SELECT :run,:index,external_id FROM unnest(CAST(:ids AS text[])) AS hits(external_id)
            ON CONFLICT DO NOTHING
            """, run=run_id, index=index, ids=list(links)).rowcount
        entry["collected"] += inserted
    entry["finished"] = finished


def audit_totals(saved):
    entries = [entry for entry in saved.get("audit", {}).values() if entry["finished"]]
    return {
        "audit_mismatches": sum(entry["reported"] is not None and entry["collected"] != entry["reported"]
                                for entry in entries),
        "audit_unknown": sum(entry["reported"] is None for entry in entries),
    }


def store_page(conn, run_id, profile_id, links, remote=False):
    ids = list(links)
    if not ids:
        return {"found": 0,"new": 0,"updated": 0,"skipped": 0}
    new_hits = [
        item["external_id"] for item in rows(conn, """
            INSERT INTO browser_search_hits(run_id,external_id)
            SELECT :run,external_id FROM unnest(CAST(:ids AS text[])) AS hits(external_id)
            ON CONFLICT DO NOTHING RETURNING external_id
            """, run=run_id, ids=ids)
    ]
    found = len(new_hits)
    # A known publication may be found by a different search group.
    query(conn, """
        INSERT INTO vacancy_profiles(vacancy_id,profile_id)
        SELECT DISTINCT p.vacancy_id,:profile FROM vacancy_publications p
        JOIN vacancies v ON v.id=p.vacancy_id
        WHERE p.external_id=ANY(:ids) AND p.retired_at IS NULL AND NOT v.classification_confirmed
        ON CONFLICT DO NOTHING
        """, ids=ids, profile=profile_id)
    known = {item["external_id"] for item in rows(conn, """
        SELECT external_id FROM vacancy_publications WHERE external_id=ANY(:ids)
        """, ids=ids)}
    cards = [{"external_id": key, "canonical_url": url} for key,url in links.items() if key not in known]
    result = ingest(conn, "hh_browser_search", digest([run_id,profile_id,cards]), cards, [], selected=(profile_id,)) if cards else {
        "new": 0, "updated": 0,
    }
    if remote:
        query(conn, """UPDATE vacancies SET remote_hit=true
                       WHERE external_id=ANY(:ids) AND NOT remote_hit""", ids=ids)
    return {"found": found,"new": result["new"],"updated": result["updated"],
            "skipped": max(0, found-result["new"]-result["updated"]), "rechecks": 0}


def search_live(conn, run, selected):
    if not settings.hh_browser_allowed:
        raise HhDetailError("BLOCKED", "Для реального HH доступ браузерного агента выключен.")
    saved = run["browser_cursor"]
    if saved is None:
        profiles = rows(conn, "SELECT * FROM search_profiles WHERE enabled ORDER BY id")
        if selected is not None:
            profiles = [p for p in profiles if p["id"] in selected]
        saved = {"plan": query_plan(profiles), "index": 0, "visited": [], "url": None, "scope": "moscow-remote-v2"}
    conn.commit()
    plan = saved["plan"]
    if "audit" not in saved:
        saved["audit"] = {
            str(index): {"reported": None, "collected": 0, "finished": True}
            for index in range(saved["index"])
        }
    totals = dict(found=0, new=0, updated=0, skipped=0, rechecks=0, pages=0, finished_queries=0, total_queries=len(plan))
    totals.update(run["counters"])
    if saved["index"] >= len(plan):
        return totals
    with browser_session(settings.private_dir / "hh-browser", channel=settings.hh_browser_channel) as ctx:
        page = ctx.pages[0]
        item = plan[saved["index"]]
        url = saved["url"] or item["url"]
        with conn.begin():
            if one(conn, "SELECT status FROM search_runs WHERE id=:id", id=run["id"])["status"] != "RUNNING":
                return totals
            query(conn, "UPDATE search_runs SET browser_cursor=CAST(:cursor AS jsonb) WHERE id=:id",
                  cursor=encode(saved | {"url": url}), id=run["id"])
            record_access(conn)
        signature = page_signature(url)
        if signature in saved["visited"]:
            raise HhDetailError("UNAVAILABLE", "HH повторил страницу выдачи. Список сохранён частично.")
        links, next_url = search_page(page, url)
        reported = displayed_result_count(page)
        with conn.begin():
            current = one(conn, "SELECT status FROM search_runs WHERE id=:id FOR UPDATE", id=run["id"])
            if current["status"] != "RUNNING":
                return totals
            for key, value in store_page(conn, run["id"], item["profile"], links, item.get("remote", False)).items():
                totals[key] += value
            audit_page(conn, run["id"], saved["index"], links, reported, saved, not next_url)
            if links or reported == 0:
                record_success(conn)
            totals.update(audit_totals(saved))
            totals["pages"] += 1
            saved["visited"].append(signature)
            saved["url"] = next_url
            if not next_url:
                saved["index"] += 1
                totals["finished_queries"] = saved["index"]
                saved["visited"] = []
            query(conn, """
                UPDATE search_runs SET browser_cursor=CAST(:cursor AS jsonb),counters=CAST(:data AS jsonb)
                WHERE id=:id
                """, id=run["id"], cursor=encode(saved), data=encode(totals))
    return totals


def tick_agent_search():
    with engine.connect() as conn:
        if not one(conn, "SELECT pg_try_advisory_lock(:key) AS ok", key=DETAIL_LOCK)["ok"]:
            return
        try:
            query(conn, """
                UPDATE search_runs SET status='INTERRUPTED',finished_at=now()
                WHERE adapter IN ('hh_browser_demo','hh_browser_search') AND status='RUNNING'
                """)
            config = preferences(conn, "hh_browser_options", {})
            if settings.hh_browser_allowed and config.get("schedule") and not config.get("paused"):
                query(conn, """
                    INSERT INTO search_runs(adapter,status) SELECT 'hh_browser_search','QUEUED'
                    WHERE NOT EXISTS(SELECT 1 FROM search_runs WHERE adapter='hh_browser_search'
                      AND (started_at>=now()-make_interval(mins=>:minutes) OR status='QUEUED' OR browser_retry_at>now()))
                    """, minutes=config.get("interval", 60))
            run = one(conn, f"""
                UPDATE search_runs SET status='RUNNING'
                WHERE id=(SELECT id FROM search_runs WHERE adapter IN ('hh_browser_demo','hh_browser_search')
                          AND status='QUEUED'
                          AND (adapter='hh_browser_demo' OR (NOT :paused
                          AND coalesce(({SLOW_UNTIL_SQL})<=now(),true) AND NOT EXISTS(
                              SELECT 1 FROM search_runs earlier WHERE earlier.adapter='hh_browser_search'
                              AND earlier.browser_retry_at>now()
                          ) AND NOT EXISTS(
                              SELECT 1 FROM hh_detail_fetches limited WHERE limited.status='BLOCKED'
                              AND limited.next_retry_at>now()
                          )))
                          ORDER BY id LIMIT 1) RETURNING *
                """, paused=bool(config.get("paused")))
            conn.commit()
            if not run:
                return
            result, reason, status, retry = None, None, "OK", None
            try:
                if run["adapter"] == "hh_browser_demo":
                    with TemporaryDirectory(prefix="jobscout-demo-") as profile:
                        result = demo_check(profile)
                else:
                    result = search_live(conn, run, config.get("profiles"))
                    if result["finished_queries"] < result["total_queries"]:
                        status = "QUEUED"
                    elif result.get("audit_mismatches") or result.get("audit_unknown"):
                        status = "PARTIAL"
                        reason = "Сверка выявила расхождения или HH не показал число результатов."
            except HhDetailError as exc:
                conn.rollback()
                status, reason, retry = exc.status, str(exc), exc.retry_seconds
            except Exception:
                conn.rollback()
                status, reason = "ERROR", "Не удалось завершить задачу браузера."
            with conn.begin():
                if status == "BLOCKED" and run["adapter"] == "hh_browser_search":
                    if "HTTP 403" in (reason or ""):
                        retry = after_forbidden(conn, retry)
                    else:
                        set_preference(conn, "hh_browser_options", config | {"paused": True})
                query(conn, """
                    UPDATE search_runs SET status=:status,error_summary=:reason,
                        finished_at=CASE WHEN :status='QUEUED' THEN NULL ELSE now() END,
                        browser_retry_at=now()+make_interval(secs=>CAST(:retry AS double precision)),
                        counters=coalesce(CAST(:counts AS jsonb),counters) WHERE id=:id AND status='RUNNING'
                    """, status=status, reason=reason, retry=retry, counts=encode(result) if result else None, id=run["id"])
        finally:
            conn.rollback()
            query(conn, "SELECT pg_advisory_unlock(:key)", key=DETAIL_LOCK)
            conn.commit()
