from alembic import op

revision = "05"
down_revision = "04"


def upgrade():
    sql = """
    ALTER TABLE mail_sources ADD COLUMN enabled boolean NOT NULL DEFAULT false;
    ALTER TABLE mail_sources ADD COLUMN interval_minutes integer NOT NULL DEFAULT 60 CHECK(interval_minutes BETWEEN 15 AND 1440);
    ALTER TABLE mail_sources ADD COLUMN next_run_at timestamptz;
    CREATE TABLE notifications (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, event_key text NOT NULL UNIQUE,
      vacancy_id bigint REFERENCES vacancies, kind text NOT NULL, message text NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now(), seen_at timestamptz
    );
    """
    for statement in sql.split(";"):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)
