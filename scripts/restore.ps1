param(
    [Parameter(Mandatory)][string]$Backup,
    [string]$Database = "jobscout_restore",
    [switch]$RestoreResumeFiles
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if ($Database -cnotmatch '^jobscout_restore(?:_[a-z0-9]{1,30})?$') {
    throw "Use a new database named jobscout_restore or jobscout_restore_suffix."
}
$checksums = Get-Content -LiteralPath (Join-Path $Backup "SHA256SUMS")
foreach ($name in @("database.dump", "resumes.tar.gz")) {
    $actual = (Get-FileHash -LiteralPath (Join-Path $Backup $name) -Algorithm SHA256).Hash
    if ($checksums -notcontains "$actual  $name") { throw "Invalid backup checksum for $name." }
}
$tag = [Guid]::NewGuid().ToString('N')
$dump = "/tmp/jobscout-$tag.dump"
$archive = "/private/.restore-$tag.tar.gz"
try {
    docker compose exec -T db createdb -U jobscout $Database
    docker compose cp (Join-Path $Backup "database.dump") "db:${dump}"
    docker compose exec -T db pg_restore -U jobscout --exit-on-error --single-transaction -d $Database $dump
    docker compose exec -T db psql -U jobscout -d $Database -v ON_ERROR_STOP=1 -c 'SELECT version_num FROM alembic_version; SELECT count(*) FROM vacancies; SELECT count(*) FROM application_events;'
    if ($RestoreResumeFiles) {
        docker compose cp (Join-Path $Backup "resumes.tar.gz") "app:${archive}"
        docker compose exec -T app python -c "import tarfile; tarfile.open('$archive').extractall('/private', filter='data')"
    }
}
finally {
    docker compose exec -T db rm -f $dump
    if ($RestoreResumeFiles) { docker compose exec -T app rm -f $archive }
}
