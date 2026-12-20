from alembic import op

revision = "10q"
down_revision = "10p"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN salary_period text")
    op.execute("""UPDATE job_runs SET status='CANCELLED', finished_at=now()
                  WHERE job_type='letter' AND status IN ('QUEUED','RUNNING')""")
