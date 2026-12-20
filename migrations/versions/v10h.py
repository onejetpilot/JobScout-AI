from alembic import op

revision = "10h"
down_revision = "10g"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN area_region text")
    op.execute("CREATE INDEX vacancies_area ON vacancies(lower(area))")
    op.execute("CREATE INDEX vacancies_area_region ON vacancies(lower(area_region))")
