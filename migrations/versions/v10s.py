from alembic import op
from sqlalchemy import text
from app.commute import minutes

revision = "10s"
down_revision = "10r"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN commute_minutes integer")
    c = op.get_bind()
    for row in c.execute(text("SELECT id,distance_station,work_lat,work_lng FROM vacancies WHERE distance_km IS NOT NULL")):
        value = minutes(row.distance_station,row.work_lat,row.work_lng)
        if value is not None:
            c.execute(text("UPDATE vacancies SET commute_minutes=:value WHERE id=:id"),dict(value=value,id=row.id))
