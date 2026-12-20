from alembic import op

revision = "03"
down_revision = "02"


def upgrade():
    sql = """
    CREATE TABLE cover_letters (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, vacancy_id bigint NOT NULL REFERENCES vacancies,
      resume_version_id bigint NOT NULL REFERENCES resume_versions, UNIQUE(vacancy_id,resume_version_id)
    );
    CREATE TABLE cover_letter_versions (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, letter_id bigint NOT NULL REFERENCES cover_letters,
      input_hash text NOT NULL, vacancy_snapshot jsonb NOT NULL, body text NOT NULL, model_id text NOT NULL,
      config jsonb NOT NULL, facts jsonb NOT NULL, warnings jsonb NOT NULL,
      author text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX letter_version_latest ON cover_letter_versions(letter_id,id DESC);
    """
    for statement in sql.split(";"):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)
