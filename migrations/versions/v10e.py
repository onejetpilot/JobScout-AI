from alembic import op

revision = "10e"
down_revision = "10d"


def upgrade():
    for field in ("employment_type","responsibilities","requirements","conditions"):
        op.execute(f"ALTER TABLE vacancies ADD COLUMN {field} text")
    op.execute("""
        CREATE TABLE hh_detail_fetches (
            vacancy_id bigint PRIMARY KEY REFERENCES vacancies,
            external_id text NOT NULL,
            status text NOT NULL CHECK(status IN ('RUNNING','READY','RETRY','UNAVAILABLE','BLOCKED')),
            attempts integer NOT NULL DEFAULT 0,
            message text,
            force_check boolean NOT NULL DEFAULT false,
            started_at timestamptz NOT NULL DEFAULT now(),
            next_retry_at timestamptz
        )
    """)
    op.execute("""
        CREATE TABLE automatic_cover_jobs (
            input_hash text PRIMARY KEY,
            vacancy_id bigint NOT NULL REFERENCES vacancies,
            created_at timestamptz NOT NULL DEFAULT now()
        )
    """)
