from alembic import op

revision = "10b"
down_revision = "10a"


def upgrade():
    op.execute("""
        CREATE TABLE employer_replies (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            fingerprint text NOT NULL UNIQUE,
            vacancy_id bigint REFERENCES vacancies,
            external_id text,
            kind text NOT NULL CHECK(kind IN ('invitation','rejection','message')),
            subject text NOT NULL,
            received_at timestamptz NOT NULL DEFAULT now(),
            read_at timestamptz
        )
    """)
    op.execute("CREATE INDEX employer_replies_by_vacancy ON employer_replies(vacancy_id,received_at DESC)")
    op.execute("CREATE INDEX employer_replies_unread ON employer_replies(received_at DESC) WHERE read_at IS NULL")
