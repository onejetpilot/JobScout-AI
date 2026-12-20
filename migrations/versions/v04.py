from alembic import op

revision = "04"
down_revision = "03"


def upgrade():
    sql = """
    ALTER TABLE applications ADD COLUMN resume_version_id bigint REFERENCES resume_versions;
    ALTER TABLE applications ADD COLUMN letter_version_id bigint REFERENCES cover_letter_versions;
    ALTER TABLE applications ADD COLUMN interview_step text;
    ALTER TABLE applications ADD COLUMN next_contact_at timestamptz;
    ALTER TABLE applications ADD COLUMN rejection_reason text;
    CREATE INDEX application_stage_contact ON applications(stage,next_contact_at);
    """
    for statement in sql.split(";"):
        if statement.strip():
            op.get_bind().exec_driver_sql(statement)
