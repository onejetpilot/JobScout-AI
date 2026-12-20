from alembic import op

revision = "10m"
down_revision = "10l"


def upgrade():
    # Preserve letter history when its source resume is explicitly detached.
    op.execute("ALTER TABLE cover_letters ALTER COLUMN resume_version_id DROP NOT NULL")
