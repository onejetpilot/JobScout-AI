from alembic import op

revision = "10o"
down_revision = "10n"


def upgrade():
    # Existing records are history, including any unexpired HH rate limits.
    op.execute("ALTER TABLE hh_detail_fetches ADD COLUMN initial_load boolean NOT NULL DEFAULT false")
