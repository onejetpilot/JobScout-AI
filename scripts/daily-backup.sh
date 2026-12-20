set -euo pipefail
umask 077
cd /copies
while true; do
    day=$(date -u +%Y%m%d)
    target="jobscout-daily-$day"
    if [[ ! -d "$target" ]]; then
        stage=$(mktemp -d .pending-XXXXXXXX)
        trap 'rm -rf -- "$stage"' EXIT
        pg_dump -Fc -f "$stage/database.dump"
        if [[ -d /private/resumes ]]; then
            tar -C /private -czf "$stage/resumes.tar.gz" resumes
        else
            tar -czf "$stage/resumes.tar.gz" -T /dev/null
        fi
        # Verify the dump in a disposable local cluster with no TCP listener.
        check=$(mktemp -d)
        chown postgres "$check"
        gosu postgres initdb -D "$check/db" -U postgres --no-locale -E UTF8 >/dev/null
        gosu postgres pg_ctl -D "$check/db" -o "-k $check -c listen_addresses=''" -w start >/dev/null
        pg_restore -h "$check" -U postgres -d postgres --no-owner --no-privileges --exit-on-error "$stage/database.dump"
        tar -xzf "$stage/resumes.tar.gz" -C "$check"
        psql -h "$check" -U postgres -d postgres -At -v ON_ERROR_STOP=1 -c 'SELECT DISTINCT original_key FROM resume_versions WHERE original_key IS NOT NULL' |
        while read -r key; do
            [[ "$key" =~ ^[0-9a-f]{64}\.(pdf|txt|docx)$ ]]
            echo "${key%%.*}  $check/resumes/$key" | sha256sum --check --status
        done
        gosu postgres pg_ctl -D "$check/db" -m fast -w stop >/dev/null
        rm -rf -- "$check"
        (cd "$stage" && sha256sum database.dump resumes.tar.gz > SHA256SUMS)
        mv "$stage" "$target"
        trap - EXIT
    fi
    export BACKUP_DAY="$day"
    psql -v ON_ERROR_STOP=1 -v day="$BACKUP_DAY" <<'SQL'
INSERT INTO app_settings(key,value) VALUES ('daily_backup',to_jsonb(:'day'::text)),('verified_backup',to_jsonb(:'day'::text))
ON CONFLICT(key) DO UPDATE SET updated_at=now(),value=excluded.value
WHERE app_settings.value<>excluded.value;
SQL
    sleep 3600
done
