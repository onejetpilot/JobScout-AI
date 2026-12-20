from alembic import op

revision = "10f"
down_revision = "10e"


def upgrade():
    op.execute("ALTER TABLE search_runs ADD COLUMN browser_cursor jsonb")
    op.execute("ALTER TABLE search_runs ADD COLUMN browser_retry_at timestamptz")
    op.execute("""
        CREATE TABLE browser_search_hits (
            run_id bigint REFERENCES search_runs ON DELETE CASCADE,
            external_id text NOT NULL,
            PRIMARY KEY (run_id, external_id)
        )
    """)
