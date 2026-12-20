from alembic import op
from sqlalchemy import text
from app.work_format import infer

revision = "10p"
down_revision = "10o"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN inferred_format text, ADD COLUMN work_address text")
    conn = op.get_bind()
    records = conn.execute(text("SELECT id,description FROM vacancies WHERE nullif(trim(work_format),'') IS NULL AND description IS NOT NULL"))
    hints = [{"id": row.id,"hint": hint} for row in records if (hint := infer(row.description))]
    if hints:
        conn.execute(text("UPDATE vacancies SET inferred_format=:hint WHERE id=:id"), hints)
