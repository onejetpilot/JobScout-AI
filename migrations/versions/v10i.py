from alembic import op

revision = "10i"
down_revision = "10h"


def upgrade():
    op.execute("""
        CREATE TABLE browser_query_hits (
            run_id bigint NOT NULL REFERENCES search_runs ON DELETE CASCADE,
            query_index integer NOT NULL,
            external_id text NOT NULL,
            PRIMARY KEY (run_id, query_index, external_id)
        )
    """)
