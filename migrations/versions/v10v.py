from alembic import op

revision = "10v"
down_revision = "10u"


def upgrade():
    op.execute("ALTER TABLE vacancies ADD COLUMN remote_hit boolean NOT NULL DEFAULT false")
    op.execute("UPDATE search_profiles SET filters=filters - 'region' - 'area_id' - 'remote'")
    op.execute("UPDATE app_settings SET value=value-'territory' WHERE key LIKE 'filters:%'")
    op.execute("""UPDATE search_runs SET status='STOPPED',finished_at=now()
                  WHERE adapter='hh_browser_search' AND status IN ('QUEUED','RUNNING')
                  AND browser_cursor IS NOT NULL""")
