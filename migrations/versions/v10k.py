from alembic import op

revision = "10k"
down_revision = "10j"


def upgrade():
    op.execute("""
        CREATE TABLE resume_suggestions (
            version_id bigint PRIMARY KEY REFERENCES resume_versions ON DELETE CASCADE,
            facts jsonb, model text NOT NULL, attempts integer NOT NULL DEFAULT 1,
            updated_at timestamptz NOT NULL DEFAULT now()
        )
    """)
