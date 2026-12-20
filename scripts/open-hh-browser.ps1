param(
    [ValidateSet('Edge','Chrome')][string]$Browser = 'Edge',
    [switch]$Login,
    [switch]$LocalTest,
    [switch]$CheckOnly
)
$ErrorActionPreference = 'Stop'
$relativePath = if ($Browser -eq 'Edge') { 'Microsoft\Edge\Application\msedge.exe' } else { 'Google\Chrome\Application\chrome.exe' }
$browserExe = @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:LOCALAPPDATA) |
    Where-Object { $_ } |
    ForEach-Object { Join-Path $_ $relativePath } |
    Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } |
    Select-Object -First 1
if (-not $browserExe) { throw "$Browser is not installed." }
$project = Split-Path -Parent $PSScriptRoot
$profile = Join-Path $project ('data\hh-browser-windows\' + $Browser.ToLowerInvariant())
if ($CheckOnly) { Write-Output "$Browser is available. JobScout uses a dedicated Windows profile."; exit 0 }
[void](New-Item -ItemType Directory -Force -Path $profile)
$url = if ($LocalTest) { 'http://localhost:8000/health' } elseif ($Login) { 'https://hh.ru/account/login' } else { 'https://hh.ru/' }
Start-Process -FilePath $browserExe -ArgumentList @('--new-window', ('--user-data-dir="' + $profile + '"'), $url) -WindowStyle Normal

