param([switch]$CheckOnly)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

try {
    $docker = Get-Command docker.exe -ErrorAction SilentlyContinue
    $desktop = Join-Path $env:LOCALAPPDATA 'Programs\DockerDesktop\Docker Desktop.exe'
    if (-not (Test-Path -LiteralPath $desktop)) {
        $desktop = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
    }
    if (-not $docker) {
        $bin = Join-Path (Split-Path -Parent $desktop) 'resources\bin\docker.exe'
        if (-not (Test-Path -LiteralPath $bin)) { throw 'Docker Desktop was not found.' }
    } else {
        $bin = $docker.Source
    }

    & $bin info --format '{{.ServerVersion}}' 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        if (-not (Test-Path -LiteralPath $desktop)) { throw 'Start Docker Desktop and try again.' }
        Write-Host 'Starting Docker Desktop...'
        Start-Process -FilePath $desktop -WindowStyle Hidden
        $deadline = (Get-Date).AddMinutes(3)
        do {
            Start-Sleep -Seconds 3
            & $bin info --format '{{.ServerVersion}}' 2>$null | Out-Null
        } until ($LASTEXITCODE -eq 0 -or (Get-Date) -ge $deadline)
        if ($LASTEXITCODE -ne 0) { throw 'Docker did not start within 3 minutes.' }
    }

    & $bin compose up -d
    if ($LASTEXITCODE -ne 0) { throw 'Could not start JobScout containers.' }
    $deadline = (Get-Date).AddSeconds(45)
    do {
        try {
            $health = Invoke-RestMethod 'http://127.0.0.1:8000/health' -TimeoutSec 2
            if ($health.database -eq 'ok') {
                if (-not $CheckOnly) { Start-Process 'http://localhost:8000/' }
                Write-Host 'JobScout is ready.'
                exit 0
            }
        } catch {
            Start-Sleep -Seconds 2
        }
    } while ((Get-Date) -lt $deadline)
    throw 'JobScout did not pass its health check.'
} catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    if (-not $CheckOnly) { Read-Host 'Press Enter to close this window' }
    exit 1
}
