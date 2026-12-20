from alembic import op
from sqlalchemy import text
from app.distance import estimate

revision = "10r"
down_revision = "10q"


def upgrade():
    op.execute("""ALTER TABLE vacancies ADD COLUMN work_lat double precision,
               ADD COLUMN work_lng double precision, ADD COLUMN distance_km double precision,
               ADD COLUMN distance_station text""")
    conn = op.get_bind()
    for row in conn.execute(text("SELECT id,work_address FROM vacancies WHERE work_address IS NOT NULL")):
        distance, station = estimate(row.work_address)
        if distance is not None:
            conn.execute(text("""UPDATE vacancies SET distance_km=:km,distance_station=:station
                                 WHERE id=:id"""), dict(km=distance,station=station,id=row.id))
