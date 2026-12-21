import json

from alembic import op
from sqlalchemy import text

revision = "10t"
down_revision = "10s"

QUERIES = [
    "Data Product Manager", "Data Product Owner", "Product Manager Data Engineer",
    "Product Manager Data Platform", "Product Owner Data Platform",
    "Product Manager BI", "Product Owner BI",
    "Product Manager DWH", "Product Owner DWH",
    "менеджер продукта платформы данных", "владелец платформы данных",
    "менеджер продукта аналитической платформы", "владелец продукта DWH",
    "владелец продукта BI", "руководитель продукта платформы данных",
]


def upgrade():
    conn = op.get_bind()
    profile = conn.execute(text("""
        INSERT INTO search_profiles(name, queries, filters)
        SELECT 'Продукты и платформы данных', CAST(:queries AS jsonb), filters
        FROM search_profiles WHERE id=2 RETURNING id
    """), {"queries": json.dumps(QUERIES, ensure_ascii=False)}).scalar_one()
    conn.execute(text("""
        UPDATE app_settings SET value=jsonb_set(value,'{profiles}',
            (value->'profiles') || jsonb_build_array(CAST(:profile AS integer)))
        WHERE key='hh_browser_options' AND jsonb_typeof(value->'profiles')='array'
    """), {"profile": profile})
    conn.execute(text("""
        INSERT INTO vacancy_profiles(vacancy_id,profile_id,matched_query)
        SELECT v.id,p.id,hit.phrase FROM vacancies v
        JOIN search_profiles p ON p.id=:profile
        CROSS JOIN LATERAL (
            SELECT phrase FROM jsonb_array_elements_text(p.queries) AS q(phrase)
            WHERE strpos(lower(v.title),lower(phrase))>0 LIMIT 1
        ) hit WHERE NOT v.classification_confirmed ON CONFLICT DO NOTHING
    """), {"profile": profile})
