import time
from contextlib import ExitStack

from playwright.sync_api import Error as BrowserError

from app.config import engine, settings
from app.db import digest, one, query
from app.hh_details import HhDetailError
from app.browser_agent import browser_session, read_card
from app.importer import delete_denied, ingest
from app.talent import preferences, set_preference

DETAIL_LOCK = 624015580
BATCH_SIZE = 5
CARD_INTERVAL_SECONDS = 10
SEARCH_INTERVAL_SECONDS = 6
SEARCH_PENDING_SQL = """EXISTS(SELECT FROM search_runs WHERE adapter = 'hh_browser_search'
                              AND status IN ('QUEUED','RUNNING'))"""


SLOW_UNTIL_SQL = f"""
    SELECT f.updated_at + make_interval(secs=>greatest({SEARCH_INTERVAL_SECONDS},
        ceil(CAST(s.value AS integer) / power(2, coalesce(CAST(p.value AS integer),0) / 2))))
    FROM app_settings s JOIN app_settings f ON f.key='hh_last_access'
    LEFT JOIN app_settings p ON p.key='hh_recovery_successes' AND p.updated_at>=s.updated_at
    WHERE s.key='hh_403_interval' AND s.updated_at>now()-interval '24 hours'
"""


def record_success(conn):
    # Only verified browser responses count. Keep the last 403 timestamp and
    # penalty intact so a repeat restriction still increases the cooldown.
    query(conn, """
        INSERT INTO app_settings(key,value)
        SELECT 'hh_recovery_successes',to_jsonb(1) FROM app_settings
        WHERE key='hh_403_interval' AND updated_at>now()-interval '24 hours'
        ON CONFLICT(key) DO UPDATE SET value=to_jsonb(CAST(app_settings.value AS integer)+1),
            updated_at=now() WHERE CAST(app_settings.value AS integer)<12
    """)


def record_access(conn):
    query(conn, """
        INSERT INTO app_settings(key,value) VALUES('hh_last_access','true')
        ON CONFLICT(key) DO UPDATE SET updated_at=now()
    """)


def after_forbidden(conn, retry):
    # Persist across restarts. Decay after a day without another 403.
    previous = one(conn, """
        SELECT value FROM app_settings WHERE key='hh_403_interval'
          AND updated_at>now()-interval '24 hours'
    """)
    seconds = min(300, previous["value"] * 2) if previous else 60
    set_preference(conn, "hh_403_interval", seconds)
    set_preference(conn, "hh_recovery_successes", 0)
    return max(retry or 0, seconds * 60)


INITIAL_LOAD_SQL = """
    v.source_platform='hh' AND v.availability_status='UNKNOWN'
    AND f.initial_load AND NOT f.status_only AND f.external_id=v.external_id
    AND NOT EXISTS(SELECT FROM applications a WHERE a.vacancy_id=v.id AND (a.hidden OR a.stage='SKIPPED'))
"""
ELIGIBLE_CARD_SQL = f"""{INITIAL_LOAD_SQL}
    AND ((f.status IN ('RETRY','BLOCKED') AND f.next_retry_at<=now())
      OR (f.status='RUNNING' AND f.started_at<now()-interval '2 minutes'))
"""
PRIMARY_PENDING_SQL = f"""EXISTS (
    SELECT FROM vacancies v JOIN hh_detail_fetches f ON f.vacancy_id=v.id
    WHERE {ELIGIBLE_CARD_SQL}
)"""


def resume_checks(conn):
    options = preferences(conn, "hh_browser_options", {})
    if options.get("paused"):
        set_preference(conn, "hh_browser_options", options | {"paused": False})
    return query(conn, f"""
        UPDATE hh_detail_fetches f SET status='RETRY',next_retry_at=now()
        FROM vacancies v WHERE v.id=f.vacancy_id AND {INITIAL_LOAD_SQL}
        AND f.status='RUNNING' AND f.started_at<now()-interval '2 minutes'
        """).rowcount


def claim(conn):
    return one(conn, f"""
        WITH candidate AS (
            SELECT v.id FROM vacancies v JOIN hh_detail_fetches f ON f.vacancy_id=v.id
            WHERE {ELIGIBLE_CARD_SQL}
              AND NOT {SEARCH_PENDING_SQL}
              AND NOT EXISTS(SELECT FROM app_settings WHERE key='hh_last_card'
                             AND updated_at > clock_timestamp()-make_interval(secs=>{CARD_INTERVAL_SECONDS}))
              AND coalesce(({SLOW_UNTIL_SQL})<=now(),true)
              AND NOT EXISTS(SELECT FROM app_settings WHERE key='hh_network_failures'
                  AND value='3'::jsonb AND updated_at>now()-interval '5 minutes')
              AND NOT EXISTS(SELECT 1 FROM hh_detail_fetches b WHERE b.status='BLOCKED' AND b.next_retry_at>now())
              AND NOT EXISTS(SELECT 1 FROM search_runs b WHERE b.adapter='hh_browser_search'
                             AND b.status='BLOCKED' AND b.browser_retry_at>now())
            ORDER BY f.attempts, v.first_seen_at DESC,v.id DESC LIMIT 1 FOR UPDATE OF f SKIP LOCKED
        )
        UPDATE hh_detail_fetches SET status='RUNNING',attempts=attempts+1,
            started_at=now(),next_retry_at=NULL,message=NULL
        WHERE vacancy_id=(SELECT id FROM candidate)
        RETURNING vacancy_id,external_id,attempts,status_only,force_check
        """)



def tick_hh_details(stopping=lambda: False):
    if not settings.hh_browser_allowed:
        return
    with engine.connect() as conn:
        if not preferences(conn, "hh_browser_options", {}).get("auto_details"):
            return
        if not one(conn, "SELECT pg_try_advisory_lock(:key) AS ok", key=DETAIL_LOCK)["ok"]:
            return
        try:
            with ExitStack() as stack:
                page = None
                for index in range(BATCH_SIZE):
                    options = preferences(conn, "hh_browser_options", {})
                    if stopping() or options.get("paused") or not options.get("auto_details", False):
                        return
                    started = claim(conn)
                    if not started:
                        return
                    conn.commit()
                    try:
                        if page is None:
                            context = stack.enter_context(browser_session(
                                settings.private_dir / "hh-browser", channel=settings.hh_browser_channel))
                            page = context.pages[0]
                        record_access(conn)
                        query(conn, """INSERT INTO app_settings(key,value,updated_at)
                              VALUES('hh_last_card','true',clock_timestamp())
                              ON CONFLICT(key) DO UPDATE SET updated_at=clock_timestamp()""")
                        conn.commit()
                        begin = time.monotonic()
                        availability, details = read_card(page, started["external_id"])
                    except HhDetailError as exc:
                        save_check(conn, started, status=exc.status, error=str(exc), retry=exc.retry_seconds)
                        return
                    except BrowserError:
                        save_check(conn, started, status="RETRY", error="Прерван сеанс браузера.")
                        return
                    save_check(conn, started, availability=availability, details=details)
                    deadline = begin + CARD_INTERVAL_SECONDS
                    if index + 1 == BATCH_SIZE:
                        return max(0, deadline - time.monotonic())
                    while (left := deadline - time.monotonic()) > 0:
                        if stopping() or one(conn, f"SELECT 1 WHERE {SEARCH_PENDING_SQL}"):
                            return
                        conn.commit()
                        time.sleep(min(1, left))
        finally:
            conn.rollback()
            query(conn, "SELECT pg_advisory_unlock(:key)", key=DETAIL_LOCK)
            conn.commit()


def save_check(conn, started, *, availability=None, details=None, status="READY", error=None, retry=None):
    external_id = started["external_id"]
    with conn.begin():
        failures = preferences(conn, "hh_network_failures", 0)
        if status == "BLOCKED" and "HTTP 403" in (error or ""):
            retry = after_forbidden(conn, retry)
        elif status == "READY" and availability in ("ACTIVE", "ARCHIVED"):
            record_success(conn)
        if status == "RETRY":
            set_preference(conn, "hh_network_failures", min(3, failures + 1))
            delay = (300, 900, 3600, 14400, 43200)[min(4, max(0, started["attempts"]-1))]
            retry = max(retry or 0, delay)
        elif failures:
            set_preference(conn, "hh_network_failures", 0)
        if details is not None:
            query(conn, "SELECT pg_advisory_xact_lock(624015579)")
            active = one(conn, """
                SELECT id,canonical_url FROM vacancies WHERE id=:id AND external_id=:external
                AND availability_status='UNKNOWN'
                AND EXISTS(SELECT FROM hh_detail_fetches WHERE vacancy_id=:id AND initial_load)
                """, id=started["vacancy_id"], external=external_id)
            if active:
                if availability == "DENIED":
                    delete_denied(conn, active["id"], external_id)
                    return
                if details and not started["status_only"]:
                    card = dict(details, external_id=external_id, canonical_url=active["canonical_url"])
                    ingest(conn, "hh_browser", digest([active["id"],card]), [card], [])
                    active = one(conn, "SELECT id FROM vacancies WHERE external_id=:external", external=external_id)
                if active and availability in ("ACTIVE", "ARCHIVED"):
                    query(conn, """
                        UPDATE vacancies SET availability_status=:state,last_checked_at=now(),
                        status_observed_at=now(),status_reason='Подтверждено страницей HH',
                        archived_at=CASE WHEN :state<>'ACTIVE' THEN coalesce(archived_at,now()) END
                        WHERE id=:id AND external_id=:external
                        """, state=availability, id=active["id"], external=external_id)
        query(conn, """
            UPDATE hh_detail_fetches SET status=:status,message=:message,
              status_only=CASE WHEN :status IN ('RETRY','BLOCKED') THEN status_only ELSE false END,
              force_check=CASE WHEN :status IN ('RETRY','BLOCKED') THEN force_check ELSE false END,
              next_retry_at=now()+make_interval(secs=>CAST(:retry AS double precision))
            WHERE vacancy_id=:id AND external_id=:external
            """, status=status, message=error, retry=retry,
              id=started["vacancy_id"], external=external_id)
