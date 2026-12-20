from alembic import op

revision = "10l"
down_revision = "10k"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN compare_selected boolean NOT NULL DEFAULT false")
    op.execute("CREATE INDEX vacancies_selected ON vacancies(id) WHERE compare_selected")
