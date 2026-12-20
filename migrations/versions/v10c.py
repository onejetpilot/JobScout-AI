from alembic import op

revision = "10c"
down_revision = "10b"


def upgrade():
    op.execute("""
        CREATE TABLE auto_match_attempts (
            vacancy_id bigint NOT NULL REFERENCES vacancies,
            resume_version_id bigint NOT NULL REFERENCES resume_versions,
            input_hash text NOT NULL,
            attempts integer NOT NULL CHECK (attempts BETWEEN 1 AND 3),
            retry_at timestamptz,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY(vacancy_id,resume_version_id)
        )
    """)
