import re
from datetime import UTC, datetime

MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()

from app.db import one, query, rows


def same_text(left, right):
    if not left or not right:
        return False
    a = " ".join(left.casefold().split())
    return len(a) >= 60 and a == " ".join(right.casefold().split())


def publication_date(value):
    if not value:
        return None
    try:
        if isinstance(value, datetime):
            result = value
        else:
            raw = value.strip().casefold()
            russian = re.search(r"(?<!\d)(\d{1,2})\s+([а-яё]+)\s+(\d{4})(?!\d)", raw)
            if russian and russian[2] in MONTHS:
                result = datetime(int(russian[3]), MONTHS.index(russian[2]) + 1, int(russian[1]))
            elif re.fullmatch(r"\d{1,2}\.\d{1,2}\.\d{4}", raw):
                result = datetime.strptime(raw, "%d.%m.%Y")
            else:
                result = datetime.fromisoformat(raw)
    except (AttributeError, TypeError, ValueError):
        return None
    if result.tzinfo is None:
        result = result.replace(tzinfo=UTC)
    return result


def is_republication(old, card):
    date = publication_date(card.get("published_at"))
    return bool(date and old["availability_status"] in ("ARCHIVED", "UNAVAILABLE")
                and (not old["published_at"] or date > old["published_at"]))


def reconcile_link(conn, linked, card):
    """Move a bare link only when one fully described position matches unambiguously."""
    if (linked["completeness"] != "link" or linked["manual_fields"] or linked["priority"]
            or linked["classification_confirmed"] or not card.get("description")):
        return linked
    candidates = rows(conn, """
        SELECT * FROM vacancies WHERE id<>:id AND lower(title)=lower(:title)
          AND lower(employer_name)=lower(:employer) AND lower(area)=lower(:area)
          AND source_platform='hh' AND description IS NOT NULL FOR UPDATE
        """, id=linked["id"], title=card.get("title"), employer=card.get("employer_name"), area=card.get("area"))
    same = [v for v in candidates if same_text(v["description"], card["description"])]
    if len(same) != 1:
        return linked
    target = same[0]
    if target["availability_status"] in ("ARCHIVED", "UNAVAILABLE") and not is_republication(target, card):
        return linked
    params = {"old": linked["id"], "new": target["id"]}
    if one(conn, """
        SELECT 1 WHERE EXISTS(SELECT FROM applications WHERE vacancy_id=:old)
          OR EXISTS(SELECT FROM cover_letters WHERE vacancy_id=:old)
          OR EXISTS(SELECT FROM vacancy_matches WHERE vacancy_id=:old)
          OR EXISTS(SELECT FROM automatic_cover_jobs WHERE vacancy_id=:old)
          OR EXISTS(SELECT FROM auto_match_attempts WHERE vacancy_id=:old)
          OR EXISTS(SELECT FROM vacancy_publications WHERE vacancy_id=:old AND external_id<>:external)
          OR EXISTS(SELECT FROM vacancy_observations a JOIN vacancy_observations b
               USING(source_adapter,source_event_key) WHERE a.vacancy_id=:old AND b.vacancy_id=:new)
        """, **params, external=card["external_id"]):
        return linked
    query(conn, """
        INSERT INTO vacancy_profiles(vacancy_id,profile_id,matched_query)
        SELECT :new,profile_id,matched_query FROM vacancy_profiles WHERE vacancy_id=:old
        ON CONFLICT DO NOTHING
        """, **params)
    for table in ("vacancy_publications", "vacancy_observations", "employer_replies", "notifications"):
        query(conn, f"UPDATE {table} SET vacancy_id=:new WHERE vacancy_id=:old", **params)
    for table in ("vacancy_profiles", "hh_detail_fetches"):
        query(conn, f"DELETE FROM {table} WHERE vacancy_id=:old", **params)
    if linked["compare_selected"]:
        query(conn, "UPDATE vacancies SET compare_selected=true WHERE id=:new", **params)
        target = dict(target, compare_selected=True)
    query(conn, "DELETE FROM vacancies WHERE id=:old", **params)
    return target


def resolve_publication(conn, card):
    """Return (existing vacancy, is retired alias, should replace active publication)."""
    linked = one(conn, """
        SELECT v.*,p.retired_at AS publication_retired FROM vacancy_publications p
        JOIN vacancies v ON v.id=p.vacancy_id WHERE p.external_id=:id FOR UPDATE OF v
        """, id=card["external_id"])
    if linked:
        if linked["external_id"] == card["external_id"]:
            target = reconcile_link(conn, linked, card)
            return target, False, target["id"] != linked["id"] and is_republication(target, card)
        retired = bool(linked["publication_retired"])
        return linked, retired, not retired and is_republication(linked, card)
    if not all(card.get(field) for field in ("title", "employer_name", "area")):
        return None, False, False
    candidates = rows(conn, """
        SELECT * FROM vacancies WHERE source_platform='hh' AND lower(title)=lower(:title)
          AND lower(employer_name)=lower(:employer) AND lower(area)=lower(:area)
        ORDER BY id FOR UPDATE
        """, title=card["title"].strip(), employer=card["employer_name"].strip(), area=card["area"].strip())
    confirmed = [item for item in candidates if same_text(item["description"], card.get("description"))
                 or same_text(item["snippet"], card.get("snippet"))]
    if len(confirmed) != 1:
        return None, False, False
    old = confirmed[0]
    return old, False, is_republication(old, card)


def save_publication(conn, vacancy_id, card):
    query(conn, """
        INSERT INTO vacancy_publications(external_id,vacancy_id,canonical_url,published_at)
        VALUES (:external,:id,:url,:date)
        ON CONFLICT(external_id) DO UPDATE SET published_at=coalesce(EXCLUDED.published_at,vacancy_publications.published_at)
        """, external=card["external_id"], id=vacancy_id, url=card["canonical_url"],
          date=publication_date(card.get("published_at")))


def replace_publication(conn, current, card):
    query(conn, "UPDATE vacancy_publications SET retired_at=now() WHERE external_id=:id",
          id=current["external_id"])
    return one(conn, """
        UPDATE vacancies SET external_id=:external, canonical_url=:url, availability_status='UNKNOWN',remote_hit=false,
            archived_at=NULL, last_checked_at=NULL, status_observed_at=now(),
            status_reason='Позиция переопубликована на HH', updated_at=now()
        WHERE id=:id RETURNING *
        """, external=card["external_id"], url=card["canonical_url"], id=current["id"])
