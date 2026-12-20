from alembic import op

revision = "02"
down_revision = "01"


def upgrade():
    sql = """
    CREATE TABLE resumes (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, profile_id integer NOT NULL REFERENCES search_profiles,
      name text NOT NULL, archived_at timestamptz, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX resume_profile ON resumes(profile_id);
    CREATE TABLE resume_versions (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, resume_id bigint NOT NULL REFERENCES resumes,
      source_text text NOT NULL DEFAULT '', original_name text, original_key text,
      facts jsonb NOT NULL, fingerprint text NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE INDEX resume_version_latest ON resume_versions(resume_id,id DESC);
    CREATE TABLE vacancy_matches (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, vacancy_id bigint NOT NULL REFERENCES vacancies,
      resume_version_id bigint NOT NULL REFERENCES resume_versions, score real, coverage real NOT NULL,
      breakdown jsonb NOT NULL, matched_skills jsonb NOT NULL, gaps jsonb NOT NULL, explanation text NOT NULL,
      status text NOT NULL, algorithm_version text NOT NULL, model_id text NOT NULL DEFAULT '',
      input_hash text NOT NULL, analysis jsonb, created_at timestamptz NOT NULL DEFAULT now(),
      UNIQUE(input_hash,algorithm_version)
    );
    CREATE INDEX matches_card ON vacancy_matches(vacancy_id,resume_version_id,id DESC);
    CREATE TABLE app_settings (
      key text PRIMARY KEY, value jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now()
    );
    CREATE TABLE job_runs (
      id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, job_type text NOT NULL,
      payload jsonb NOT NULL, status text NOT NULL DEFAULT 'QUEUED', error_summary text,
      created_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz
    );
    CREATE INDEX queued_job ON job_runs(status,id);
    """
    for statement in sql.split(";"):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)
