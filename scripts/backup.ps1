param([string]$Destination = "data/backups")
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMdd-HHmmss-ffff")
$path = Join-Path $Destination "jobscout-$stamp"
New-Item -ItemType Directory -Path $path | Out-Null
$dump = "/tmp/jobscout-$stamp.dump"
$archive = "/tmp/jobscout-$stamp.tar.gz"
try {
    docker compose exec -T db pg_dump -U jobscout -Fc -f $dump jobscout
    docker compose cp "db:${dump}" (Join-Path $path "database.dump")
    docker compose exec -T app sh -c 'mkdir -p /private/resumes && chmod 700 /private/resumes'
    docker compose exec -T app tar -C /private -czf $archive resumes
    docker compose cp "app:${archive}" (Join-Path $path "resumes.tar.gz")
    Get-ChildItem -LiteralPath $path -File | Get-FileHash -Algorithm SHA256 |
        ForEach-Object { "$($_.Hash)  $([IO.Path]::GetFileName($_.Path))" } |
        Set-Content -LiteralPath (Join-Path $path "SHA256SUMS")
    Write-Output $path
}
finally {
    docker compose exec -T db rm -f $dump
    docker compose exec -T app rm -f $archive
}
