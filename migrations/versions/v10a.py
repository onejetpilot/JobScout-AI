from alembic import op

revision = "10a"
down_revision = "10"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN priority smallint NOT NULL DEFAULT 0 CHECK(priority BETWEEN 0 AND 3)")
    op.execute("ALTER TABLE vacancies ADD COLUMN classification_confirmed boolean NOT NULL DEFAULT false")
    op.execute("CREATE INDEX vacancy_possible_duplicate ON vacancies(lower(title),lower(employer_name),lower(area))")
    op.execute("CREATE INDEX matches_version_card ON vacancy_matches(resume_version_id,vacancy_id,created_at DESC)")
