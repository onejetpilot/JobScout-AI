import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from datetime import UTC, datetime

from app.agent_jobs import tick_agent_search
from app.hh_worker import tick_hh_details
from app.rescore import SWEEP
from app.config import engine, settings
from app.db import digest, encode, one, query, rows
from app.talent import ALGORITHM, LLMProvider, WEIGHTS, active_versions, current_recommendations, assess, match_key, preferences, score, resume_match_facts, set_preference

LOGGER = logging.getLogger(__name__)
WORK_LOCK = 624015552


def enqueue(conn, kind, payload):
    query(conn, "SELECT pg_advisory_xact_lock(:key)", key=WORK_LOCK + 1)
    if one(conn, "SELECT count(*) AS count FROM job_runs WHERE status IN ('QUEUED','RUNNING')")["count"] >= 25:
        raise ValueError("Очередь заполнена.")
    return one(conn, """
        INSERT INTO job_runs(job_type,payload) VALUES (:kind,CAST(:payload AS jsonb)) RETURNING id
        """, kind=kind, payload=encode(payload))["id"]


def resume_version(conn, version_id):
    return one(conn, """
        SELECT v.*,r.profile_id,r.name FROM resume_versions v JOIN resumes r ON v.resume_id=r.id
        WHERE v.id=:id
        """, id=version_id)


def model_match(conn, card, version, weights, provider, refresh=False):
    key = match_key(card, version, weights)
    model_key = match_key(card, version, weights, provider.model)
    existing = one(conn, "SELECT id FROM vacancy_matches WHERE input_hash=:key AND algorithm_version=:algorithm",
                   key=model_key, algorithm=ALGORITHM)
    if existing:
        if refresh:
            # The input hash is unchanged, but the queue also checks freshness by timestamp.
            query(conn, "UPDATE vacancy_matches SET created_at=now() WHERE id=:id", id=existing["id"])
        return True
    try:
        facts = resume_match_facts(version)
        result = provider.analyze(card, facts)
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return False
    analysis = result.model_dump()
    evaluated = score(card, facts, weights, version["profile_id"], analysis)
    query(conn, """
        INSERT INTO vacancy_matches(vacancy_id,resume_version_id,score,coverage,breakdown,matched_skills,gaps,
                                    explanation,status,algorithm_version,input_hash,model_id,analysis)
        SELECT vacancy_id,resume_version_id,:points,coverage,CAST(:parts AS jsonb),matched_skills,gaps,
               explanation,:status,algorithm_version,:model_key,:model,CAST(:analysis AS jsonb)
        FROM vacancy_matches WHERE input_hash=:key AND algorithm_version=:algorithm
        ON CONFLICT(input_hash,algorithm_version) DO NOTHING
        """, key=key, algorithm=ALGORITHM, model_key=model_key, model=provider.model,
          points=evaluated["score"], parts=encode(evaluated["breakdown"]),status=evaluated["status"],
          analysis=encode(analysis))
    return True


def sweep_step(conn, state, versions, weights):
    """One snapshot pair per transaction, under the normal worker lock."""
    i, j = divmod(state["index"], len(state["versions"]))
    version = next((v for v in versions if v["id"] == state["versions"][j]), None)
    card = one(conn, "SELECT * FROM vacancies WHERE id=:id", id=state["ids"][i])
    if not card or not version or len((card["description"] or card["snippet"] or "").strip()) < 40:
        state["skipped"] += 1
    else:
        assess(conn, card, version, weights)
        if not model_match(conn, card, version, weights, LLMProvider(), refresh=True):
            state["attempts"] = state.get("attempts",0) + 1
            if state["attempts"] < 3:
                set_preference(conn, SWEEP, state)
                return False
            state["failed"] += 1
    state.pop("attempts", None)
    state["index"] += 1
    if state["index"] >= state["total"]:
        state.pop("ids")
    set_preference(conn, SWEEP, state)
    return True


def tick_auto_match(conn):
    config = preferences(conn, "hh_browser_options", {})
    if not settings.ollama_model or not config.get("auto_analysis", True):
        return
    versions = {item["id"]: item for item in active_versions(conn)}
    if not versions:
        return
    weights = preferences(conn, "weights", WEIGHTS)
    sweep = preferences(conn, SWEEP, {})
    if sweep.get("ids") and sweep.get("model")==settings.ollama_model:
        return sweep_step(conn, sweep, versions.values(), weights)
    candidate = one(conn, """
        SELECT v.*, resume.id AS auto_resume, a.attempts, a.input_hash AS attempt_hash
        FROM vacancies v
        CROSS JOIN unnest(CAST(:versions AS bigint[])) AS resume(id)
        LEFT JOIN auto_match_attempts a ON a.vacancy_id=v.id AND a.resume_version_id=resume.id
        LEFT JOIN app_settings w ON w.key='weights'
        LEFT JOIN app_settings model ON model.key='auto_match_model'
        WHERE (v.compare_selected OR v.availability_status='ACTIVE') AND length(trim(coalesce(nullif(v.description,''),v.snippet,'')))>=40
          AND v.availability_status NOT IN ('ARCHIVED','UNAVAILABLE')
          AND NOT EXISTS (SELECT 1 FROM applications ap WHERE ap.vacancy_id=v.id AND (ap.hidden OR ap.stage='SKIPPED'))
          AND (a.updated_at IS NULL OR a.updated_at < greatest(v.updated_at,w.updated_at,model.updated_at)
               OR a.retry_at<=now())
          AND NOT EXISTS (SELECT 1 FROM vacancy_matches m
              WHERE m.vacancy_id=v.id AND m.resume_version_id=resume.id AND m.model_id=:model
                AND m.algorithm_version=:algorithm AND m.analysis IS NOT NULL
                AND m.created_at>=greatest(v.updated_at,w.updated_at,model.updated_at))
        ORDER BY v.compare_selected DESC, (a.retry_at IS NOT NULL),
                 EXISTS (SELECT FROM auto_match_attempts started
                         WHERE started.vacancy_id=v.id AND started.resume_version_id=ANY(:versions)
                         AND started.updated_at>=greatest(v.updated_at,w.updated_at,model.updated_at)) DESC,
                 v.last_seen_at DESC,v.id DESC,resume.id LIMIT 1
        """, versions=list(versions), model=settings.ollama_model, algorithm=ALGORITHM)
    if not candidate:
        return
    version = versions[candidate["auto_resume"]]
    key = match_key(candidate, version, weights, settings.ollama_model)
    previous = candidate["attempts"] if candidate["attempt_hash"] == key else 0
    assess(conn, candidate, version, weights)
    ok = model_match(conn, candidate, version, weights, LLMProvider(), refresh=True)
    attempts = min(3, 1 + (previous or 0))
    retry_minutes = 5 * attempts if not ok and attempts < 3 else None
    query(conn, """
        INSERT INTO auto_match_attempts(vacancy_id,resume_version_id,input_hash,attempts,retry_at)
        VALUES (:id,:resume,:key,:attempts, now()+make_interval(mins=>:retry))
        ON CONFLICT(vacancy_id,resume_version_id) DO UPDATE
        SET input_hash=EXCLUDED.input_hash,attempts=EXCLUDED.attempts,
            retry_at=EXCLUDED.retry_at,updated_at=now()
        """, id=candidate["id"], resume=version["id"], key=key, attempts=attempts, retry=retry_minutes)
    return ok


def run_job(conn, job):
    payload = job["payload"]
    if job["job_type"] != "analysis":
        return
    weights = preferences(conn, "weights", WEIGHTS)
    versions = active_versions(conn)
    for vacancy_id in payload["ids"]:
        card = one(conn, "SELECT * FROM vacancies WHERE id=:id AND compare_selected", id=vacancy_id)
        if not card:
            continue
        for version in versions:
            assess(conn, card, version, weights)
            if payload.get("ai"):
                model_match(conn, card, version, weights, LLMProvider())


class JobCancelled(Exception):
    pass


def tick_jobs(kind=None):
    lock = WORK_LOCK
    with engine.connect() as conn:
        if not one(conn, "SELECT pg_try_advisory_lock(:key) AS ok", key=lock)["ok"]:
            return
        try:
            query(conn, """UPDATE job_runs SET status='QUEUED' WHERE status='RUNNING'
                  AND (CAST(:kind AS text) IS NULL OR job_type=:kind)""", kind=kind)
            job = one(conn, """
                UPDATE job_runs SET status='RUNNING' WHERE id=(
                    SELECT id FROM job_runs WHERE status='QUEUED' AND (CAST(:kind AS text) IS NULL OR job_type=:kind) ORDER BY id LIMIT 1
                ) RETURNING *
                """, kind=kind)
            conn.commit()
            if not job:
                with conn.begin():
                    signature = {"model": settings.ollama_model, "algorithm": ALGORITHM}
                    if preferences(conn, "auto_match_model", None) != signature:
                        set_preference(conn, "auto_match_model", signature)
                    return tick_auto_match(conn)
            if job:
                try:
                    with conn.begin():
                        run_job(conn, job)
                        updated = query(conn, """
                            UPDATE job_runs SET status='OK',finished_at=now()
                            WHERE id=:id AND status='RUNNING'
                            """, id=job["id"]).rowcount
                        if not updated:
                            raise JobCancelled
                except JobCancelled:
                    pass
                except Exception:
                    conn.rollback()
                    with conn.begin():
                        query(conn, """
                            UPDATE job_runs SET status='ERROR',error_summary='Не удалось обработать задачу',
                            finished_at=now() WHERE id=:id AND status='RUNNING'
                            """, id=job["id"])
        finally:
            conn.rollback()
            query(conn, "SELECT pg_advisory_unlock(:key)", key=lock)
            conn.commit()


def notify(conn, key, kind, message, vacancy_id=None):
    query(conn, """
        INSERT INTO notifications(event_key,kind,message,vacancy_id) VALUES (:key,:kind,:message,:vacancy)
        ON CONFLICT(event_key) DO NOTHING
        """, key=key, kind=kind, message=message, vacancy=vacancy_id)


def tick_rule_matches():
    more = False
    with engine.begin() as conn:
        if not one(conn, "SELECT pg_try_advisory_xact_lock(:key) AS ok", key=WORK_LOCK + 3)["ok"]:
            return
        weights = preferences(conn, "weights", WEIGHTS)
        for version in active_versions(conn):
            cards = rows(conn, """
                SELECT v.* FROM vacancies v
                WHERE (v.compare_selected OR v.availability_status='ACTIVE') AND length(trim(coalesce(nullif(v.description,''),v.snippet,'')))>=40
                  AND v.availability_status NOT IN ('ARCHIVED','UNAVAILABLE')
                  AND NOT EXISTS (SELECT 1 FROM applications ap WHERE ap.vacancy_id=v.id AND (ap.hidden OR ap.stage='SKIPPED'))
                  AND NOT EXISTS(
                    SELECT 1 FROM vacancy_matches m WHERE m.vacancy_id=v.id AND m.resume_version_id=:resume
                    AND m.algorithm_version=:algorithm AND m.model_id=''
                    AND m.created_at >= greatest(v.updated_at,coalesce((
                        SELECT updated_at FROM app_settings WHERE key='weights'
                    ),CAST('epoch' AS timestamptz)))
                ) ORDER BY v.compare_selected DESC,v.updated_at DESC,v.id DESC LIMIT 101
                """, resume=version["id"], algorithm=ALGORITHM)
            more = more or len(cards) > 100
            for card in cards[:100]:
                assess(conn, card, version, weights, refresh=True)
    return more


def tick_notifications():
    with engine.begin() as conn:
        if not one(conn, "SELECT pg_try_advisory_xact_lock(:key) AS ok", key=WORK_LOCK + 2)["ok"]:
            return
        preferences_ = preferences(conn, "notifications", {"threshold": 70, "per_hour": 8})
        recent = one(conn, "SELECT count(*) AS count FROM notifications WHERE created_at>now()-interval '1 hour'")["count"]
        left = max(0, preferences_["per_hour"] - recent)
        if not left:
            return
        for item in rows(conn, """
            SELECT a.vacancy_id,a.next_contact_at FROM applications a
            WHERE a.next_contact_at <= now() AND a.stage IN ('APPLIED','INTERVIEW','OFFER')
              AND NOT EXISTS(SELECT 1 FROM notifications n WHERE n.event_key=
                  'contact:'||a.vacancy_id||':'||extract(epoch from a.next_contact_at)::bigint)
            LIMIT :limit
            """, limit=left):
            stamp = int(item["next_contact_at"].timestamp())
            notify(conn, f"contact:{item['vacancy_id']}:{stamp}", "contact",
                   "Наступила дата следующего контакта", item["vacancy_id"])
            left -= 1
        if not left:
            return
        relevant = current_recommendations(conn, minimum=preferences_["threshold"], limit=None, pending=True)
        ids = [m["vacancy_id"] for m in relevant if m["status"] == "READY"]
        for item in rows(conn, """
            SELECT id FROM vacancies v WHERE id=ANY(:ids) AND first_seen_at>now()-interval '7 days'
            AND NOT EXISTS (SELECT FROM notifications n WHERE n.event_key='relevant:'||v.id)
            ORDER BY first_seen_at DESC LIMIT :limit
            """, ids=ids, limit=left):
            notify(conn, f"relevant:{item['id']}", "relevant", "Новая подходящая вакансия", item["id"])



def tick_resume_suggestions():
    if not settings.ollama_model:
        return
    with engine.begin() as conn:
        if not preferences(conn, "hh_browser_options", {}).get("auto_analysis", True):
            return
        version = one(conn, """
            SELECT v.id,v.source_text FROM resumes r
            JOIN LATERAL (SELECT id,source_text FROM resume_versions WHERE resume_id=r.id ORDER BY id DESC LIMIT 1) v ON true
            LEFT JOIN resume_suggestions s ON s.version_id=v.id
            WHERE r.archived_at IS NULL AND length(trim(v.source_text))>=40
              AND (s.version_id IS NULL OR (s.facts IS NULL AND s.attempts<3 AND s.updated_at<now()-interval '10 minutes'))
            ORDER BY v.id DESC LIMIT 1
            """)
        if not version:
            return
        query(conn, """
            INSERT INTO resume_suggestions(version_id,model) VALUES (:id,:model)
            ON CONFLICT(version_id) DO UPDATE SET attempts=resume_suggestions.attempts+1, updated_at=now(),model=:model
            """, id=version["id"], model=settings.ollama_model)
    facts = LLMProvider().extract_facts(version["source_text"])
    if any(facts.values()):
        with engine.begin() as conn:
            query(conn, "UPDATE resume_suggestions SET facts=CAST(:facts AS jsonb),updated_at=now() WHERE version_id=:id",
                  facts=encode(facts), id=version["id"])


def tick_analysis():
    return tick_jobs("analysis")


worker_state = {}


async def worker(stop, operations, interval, wake=None):
    while not stop.is_set():
        delay = interval
        for operation in operations:
            try:
                worker_state[operation.__name__] = {"ok": True, "at": datetime.now(UTC), "running": True}
                started = asyncio.get_running_loop().time()
                args = (stop.is_set,) if operation is tick_hh_details else ()
                result = await asyncio.to_thread(operation, *args)
                if operation in (tick_analysis, tick_rule_matches) and result is True:
                    # Recheck for work after committing each batch. Idle workers still sleep.
                    delay = 0
                elif operation is tick_hh_details:
                    elapsed = asyncio.get_running_loop().time() - started
                    delay = result if result is not None else max(3, interval - elapsed)
                worker_state[operation.__name__] = {"ok": True, "at": datetime.now(UTC)}
            except Exception as exc:
                worker_state[operation.__name__] = {"ok": False, "at": datetime.now(UTC)}
                LOGGER.warning("Фоновая задача %s: %s", operation.__name__, type(exc).__name__)
        if not delay:
            continue
        try:
            await asyncio.wait_for((wake or stop).wait(), timeout=delay)
            if wake is not None:
                wake.clear()
        except TimeoutError:
            continue


@asynccontextmanager
async def lifespan(app):
    if not settings.run_scheduler:
        yield
        return
    stop = asyncio.Event()
    app.state.check_wake = asyncio.Event()
    schedule = [(tick_resume_suggestions, 30), (tick_analysis, 1), (tick_rule_matches, 20),
                (tick_notifications, 30), (tick_agent_search, 6), (tick_hh_details, 6)]
    tasks = [asyncio.create_task(worker(stop, (operation,), delay,
             app.state.check_wake if operation is tick_hh_details else None)) for operation, delay in schedule]
    try:
        yield
    finally:
        stop.set()
        app.state.check_wake.set()
        await asyncio.gather(*tasks)
