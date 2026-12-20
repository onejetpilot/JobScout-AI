from alembic import op

revision = "10"
down_revision = "05"


def upgrade():
    sql = """
    CREATE INDEX vacancies_published ON vacancies(published_at DESC);
    CREATE INDEX scheduled_mail ON mail_sources(next_run_at) WHERE enabled;
    CREATE INDEX notifications_unread ON notifications(created_at DESC) WHERE seen_at IS NULL;
    """
    for statement in sql.split(";"):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)
