import json

from alembic import op
from sqlalchemy import text

from app.hybrid import ANALYST_QUERIES, match_title, words

revision = "10u"
down_revision = "10t"


def upgrade():
    conn = op.get_bind()
    profile = conn.execute(text("SELECT * FROM search_profiles WHERE id=3 FOR UPDATE")).one()
    existing = {words(q) for q in profile.queries}
    added = [q for q in ANALYST_QUERIES if words(q) not in existing]
    conn.execute(text("""
        UPDATE search_profiles SET queries=queries || CAST(:new AS jsonb),updated_at=now()
        WHERE id=3
    """), {"new": json.dumps(added, ensure_ascii=False)})
    if not profile.enabled:
        return
    excluded = [s.casefold() for s in profile.filters.get("exclusions", []) if s]
    matches = []
    for card in conn.execute(text("""
        SELECT id,title FROM vacancies WHERE NOT classification_confirmed AND title IS NOT NULL
    """)):
        phrase = match_title(card.title)
        if phrase and not any(s in card.title.casefold() for s in excluded):
            matches.append({"id": card.id, "phrase": phrase})
    if matches:
        conn.execute(text("""
            INSERT INTO vacancy_profiles(vacancy_id,profile_id,matched_query)
            VALUES (:id,3,:phrase) ON CONFLICT DO NOTHING
        """), matches)
