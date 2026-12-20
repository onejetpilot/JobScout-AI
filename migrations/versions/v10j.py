from alembic import op

revision = "10j"
down_revision = "10i"


def upgrade():
    op.execute("""
        CREATE TABLE mail_retries (
            uidvalidity bigint NOT NULL, uid bigint NOT NULL,
            attempts integer NOT NULL DEFAULT 1, retry_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(uidvalidity,uid)
        )
    """)
    op.execute("CREATE INDEX fetch_by_status ON hh_detail_fetches(status, next_retry_at)")
    op.execute("CREATE INDEX match_by_version ON vacancy_matches(resume_version_id,algorithm_version,model_id,vacancy_id)")
