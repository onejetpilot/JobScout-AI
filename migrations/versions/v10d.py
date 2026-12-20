from alembic import op

revision = "10d"
down_revision = "10c"


def upgrade():
    op.execute("""
        CREATE TABLE vacancy_publications (
            external_id text PRIMARY KEY,
            vacancy_id bigint NOT NULL REFERENCES vacancies,
            canonical_url text NOT NULL,
            published_at timestamptz,
            retired_at timestamptz,
            first_seen_at timestamptz NOT NULL DEFAULT now()
        )
    """)
    op.execute("CREATE INDEX vacancy_publications_card ON vacancy_publications(vacancy_id,first_seen_at)")
    op.execute("""
        INSERT INTO vacancy_publications(external_id,vacancy_id,canonical_url,published_at,first_seen_at)
        SELECT external_id,id,canonical_url,published_at,first_seen_at FROM vacancies WHERE source_platform='hh'
    """)
