from app.db import digest, encode, one, query, rows
from app.hybrid import match_title
from app.geography import outside_scope
from app.work_format import infer
from app.distance import estimate, point
from app.commute import minutes
from app.sources import is_search_link
from app.publications import publication_date, replace_publication, resolve_publication, save_publication

FIELDS = frozenset({
    "work_lat", "work_lng",
    "salary_period",
    "title", "employer_name", "area", "area_region", "salary_from", "salary_to", "currency", "salary_gross",
    "work_format", "work_address", "experience", "description", "snippet", "skills", "published_at",
    "employment_type", "responsibilities", "requirements", "conditions",
})


def associate(conn, vacancy, selected=()):
    if vacancy.get("classification_confirmed") and not selected:
        return 0
    title = (vacancy["title"] or "").casefold()
    linked = 0
    for profile in rows(conn, "SELECT * FROM search_profiles WHERE enabled"):
        config = profile["filters"]
        exclusions = config.get("exclusions", [])
        if profile["id"] not in selected and any(p.casefold() in title for p in exclusions):
            continue
        candidate = (match_title(title, profile["queries"]) if profile["id"] == 3 else
                     next((p for p in profile["queries"] if p.casefold() in title), None))
        if candidate or profile["id"] in selected:
            query(conn, """
                INSERT INTO vacancy_profiles(vacancy_id,profile_id,matched_query)
                VALUES (:vacancy,:profile,:matched)
                ON CONFLICT (vacancy_id,profile_id) DO UPDATE SET last_seen_at=now()
                """, vacancy=vacancy["id"], profile=profile["id"], matched=candidate)
            linked += 1
    return linked


def update_card(conn, current, values, manual=False, republished=False, refresh_description=False):
    fields = set(current["manual_fields"])
    patch = {k: v for k, v in values.items() if k in FIELDS
             and (manual or v is not None and (republished or k not in fields
                  and (k != "description" or not current[k] or refresh_description)))}
    if refresh_description and not manual and ("salary_from" in values or "salary_to" in values):
        for key in ("salary_from", "salary_to", "salary_gross", "salary_period"):
            if key not in fields:
                patch[key] = values.get(key)
    if "published_at" in patch:
        patch["published_at"] = publication_date(patch["published_at"])
        if not manual and (patch["published_at"] is None or not republished and current["published_at"]
                           and patch["published_at"] < current["published_at"]):
            patch.pop("published_at")
    if "area" in patch and patch["area"] != current["area"] and "area_region" not in patch:
        patch["area_region"] = None
    if manual:
        fields.update(patch)
    if "work_address" in fields and not manual:
        patch.pop("work_lat", None)
        patch.pop("work_lng", None)
    if "work_address" in patch and patch["work_address"] != current["work_address"] and not point(
            patch.get("work_lat"), patch.get("work_lng")):
        patch.update(work_lat=None, work_lng=None)
    record = dict(current) | patch
    completeness = "full" if record["description"] else "partial" if record["title"] or record["snippet"] else "link"
    content_hash = digest({key: record[key] for key in FIELDS})
    if content_hash == current["content_hash"] and fields == set(current["manual_fields"]):
        return current
    if {"work_address","work_lat","work_lng"} & patch.keys():
        patch["distance_km"], patch["distance_station"] = estimate(
            record["work_address"], record["work_lat"], record["work_lng"])
        patch["commute_minutes"] = minutes(patch["distance_station"],record["work_lat"],record["work_lng"])
    if "description" in patch or "work_format" in patch:
        patch["inferred_format"] = None if (record["work_format"] or "").strip() else infer(record["description"])
    assignments = [f"{key}=CAST(:{key} AS jsonb)" if key == "skills" else f"{key}=:{key}"
                   for key in sorted(patch)]
    if "skills" in patch:
        patch["skills"] = encode(patch["skills"])
    assignments.extend(["manual_fields=CAST(:manual_fields AS jsonb)", "completeness=:completeness",
                        "content_hash=:content_hash", "updated_at=now()"])
    return one(conn, "UPDATE vacancies SET " + ",".join(assignments) + " WHERE id=:id RETURNING *",
               **patch, id=current["id"], manual_fields=encode(sorted(fields)),
               completeness=completeness, content_hash=content_hash)


def delete_denied(conn, vacancy_id, external_id):
    """Caller holds the import lock. A stale tab must never delete a republication."""
    if not one(conn, """SELECT id FROM vacancies WHERE id=:id AND source_platform='hh'
                        AND external_id=:ext FOR UPDATE""", id=vacancy_id, ext=external_id):
        return False
    query(conn, "UPDATE employer_replies SET vacancy_id=NULL WHERE vacancy_id=:id", id=vacancy_id)
    query(conn, "DELETE FROM job_runs WHERE payload->>'vacancy'=:vid", vid=str(vacancy_id))
    query(conn, """DELETE FROM cover_letter_versions WHERE letter_id IN
                   (SELECT id FROM cover_letters WHERE vacancy_id=:id)""", id=vacancy_id)
    for table in ("cover_letters", "automatic_cover_jobs", "auto_match_attempts", "vacancy_matches",
                  "notifications", "application_events", "applications", "vacancy_observations",
                  "hh_detail_fetches", "vacancy_profiles", "vacancy_publications"):
        query(conn, f"DELETE FROM {table} WHERE vacancy_id=:id", id=vacancy_id)
    query(conn, "DELETE FROM vacancies WHERE id=:id", id=vacancy_id)
    return True


def remove_outside(conn, vacancy):
    if not outside_scope(vacancy):
        return False
    vid = vacancy["id"]
    for table in ("browser_query_hits", "browser_search_hits"):
        query(conn, f"""DELETE FROM {table} WHERE external_id IN
                        (SELECT external_id FROM vacancy_publications WHERE vacancy_id=:id)""", id=vid)
    return delete_denied(conn, vid, vacancy["external_id"])


def ingest(conn, adapter, key, cards, pending, selected=()):
    counts = dict(processed=0, new=0, updated=0, unchanged=0, pending=0, duplicate=0, errors=0, merged=0)
    query(conn, "SELECT pg_advisory_xact_lock(:key)", key=624015579)
    inserted = query(conn, """
        INSERT INTO import_events(adapter,fingerprint) VALUES (:adapter,:key)
        ON CONFLICT DO NOTHING
        """, adapter=adapter, key=key).rowcount
    if not inserted:
        counts["duplicate"] = 1
        return counts
    for card in sorted(cards, key=lambda item: item["external_id"]):
        with conn.begin_nested():
            counts["processed"] += 1
            old, retired, republished = resolve_publication(conn, card)
            created = old is None
            if created:
                old = one(conn, """
                    INSERT INTO vacancies(external_id,canonical_url) VALUES (:external_id,:canonical_url)
                    RETURNING *
                    """, external_id=card["external_id"], canonical_url=card["canonical_url"])
            alias = old["external_id"] != card["external_id"]
            if retired:
                counts["unchanged"] += 1
                continue
            save_publication(conn, old["id"], card)
            if republished:
                old = replace_publication(conn, old, card)
            vacancy = old if alias and not republished else update_card(conn, old, card, republished=republished, refresh_description=adapter in ("hh_browser", "hh_open"))
            if (not alias or republished) and (adapter in ("hh_browser", "hh_open") or
                    card.get("description") or card.get("work_format")) and remove_outside(conn, vacancy):
                counts["excluded"] = counts.get("excluded", 0) + 1
                continue
            if (created or republished) and adapter not in ("hh_browser", "hh_open"):
                query(conn, """
                    INSERT INTO hh_detail_fetches(vacancy_id,external_id,status,attempts,next_retry_at,initial_load)
                    VALUES (:id,:ext,'RETRY',0,now(),true)
                    ON CONFLICT(vacancy_id) DO UPDATE SET external_id=EXCLUDED.external_id,
                        initial_load=true,status='RETRY',status_only=false,force_check=false,
                        attempts=0,next_retry_at=now(),message=NULL,started_at=now()
                    """, id=vacancy["id"],ext=vacancy["external_id"])
            query(conn, "UPDATE vacancies SET last_seen_at=now() WHERE id=:id", id=vacancy["id"])
            associate(conn, vacancy, selected)
            payload = {"publication_id": card["external_id"]} | {k: v for k, v in card.items() if k in FIELDS}
            fingerprint = digest(payload)
            previous = one(conn, """
                SELECT content_hash FROM vacancy_observations WHERE vacancy_id=:id AND source_adapter=:adapter
                ORDER BY id DESC LIMIT 1
                """, id=vacancy["id"], adapter=adapter)
            if not previous or previous["content_hash"] != fingerprint:
                query(conn, """
                    INSERT INTO vacancy_observations(vacancy_id,source_adapter,source_event_key,available_payload,content_hash)
                    VALUES (:id,:adapter,:key,CAST(:payload AS jsonb),:hash)
                    ON CONFLICT (vacancy_id,source_adapter,source_event_key) DO NOTHING
                    """, id=vacancy["id"], adapter=adapter, key=key, payload=encode(payload), hash=fingerprint)
            state = "new" if created else "updated" if republished or vacancy["content_hash"] != old["content_hash"] else "merged" if alias else "unchanged"
            counts[state] += 1
    for raw in pending:
        counts["pending"] += query(conn, """
            INSERT INTO pending_links(source,event_key,original_url,reason)
            VALUES (:adapter,:key,:url,:reason) ON CONFLICT DO NOTHING
            """, adapter=adapter, key=key, url=raw,
                                  reason=("Это страница поиска HH. Откройте вакансию и скопируйте адрес карточки."
                                          if is_search_link(raw) else "Требуется подтверждённая прямая ссылка HH")).rowcount
    query(conn, "UPDATE import_events SET counters=CAST(:counts AS jsonb) WHERE adapter=:adapter AND fingerprint=:key",
          counts=encode(counts), adapter=adapter, key=key)
    return counts
