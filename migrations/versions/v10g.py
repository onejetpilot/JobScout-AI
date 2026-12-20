from alembic import op

revision = "10g"
down_revision = "10f"


def upgrade():
    op.execute("ALTER TABLE hh_detail_fetches ADD COLUMN status_only boolean NOT NULL DEFAULT false")
