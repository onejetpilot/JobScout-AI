from alembic import op

revision = "10n"
down_revision = "10m"


def upgrade():
    # Legacy refresh queued every known card with a single transaction timestamp.
    # A one-card manual request, any attempted work and all embargoes stay intact.
    op.execute("""
        WITH batches AS (
            SELECT next_retry_at FROM hh_detail_fetches
            WHERE status='RETRY' AND force_check AND status_only AND attempts=0
            GROUP BY next_retry_at HAVING count(*)>1
        )
        UPDATE hh_detail_fetches f SET status='READY',force_check=false,status_only=false,
            next_retry_at=NULL,message=NULL
        FROM vacancies v,batches b
        WHERE f.vacancy_id=v.id AND f.external_id=v.external_id AND v.source_platform='hh'
          AND v.availability_status='ACTIVE' AND v.last_checked_at IS NOT NULL
          AND f.status='RETRY' AND f.force_check AND f.status_only AND f.attempts=0
          AND f.next_retry_at=b.next_retry_at
    """)
    op.execute("""
        INSERT INTO app_settings(key,value,updated_at)
        SELECT 'hh_403_interval','60'::jsonb,max(started_at) FROM hh_detail_fetches
        WHERE status='BLOCKED' AND message LIKE '%HTTP 403%' AND started_at>now()-interval '24 hours'
        HAVING count(*)>0 ON CONFLICT DO NOTHING
    """)
