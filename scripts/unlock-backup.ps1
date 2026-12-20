#requires -Version 7.4
param(
    [Parameter(Mandatory)][string]$Archive,
    [Parameter(Mandatory)][string]$KeyFile,
    [string]$Destination = "data/unlocked"
)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $Destination) { throw "Choose a new destination directory." }
$bytes = [IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $Archive).Path)
$key = [IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $KeyFile).Path)
if ($key.Length -ne 32 -or $bytes.Length -le 28) { throw "Invalid key or archive." }
$aes = [Security.Cryptography.AesGcm]::new($key,16)
$plain = [byte[]]::new($bytes.Length - 28)
try {
    $cipher = [byte[]]::new($plain.Length)
    [Array]::Copy($bytes,28,$cipher,0,$cipher.Length)
    $aes.Decrypt([byte[]]$bytes[0..11],$cipher,[byte[]]$bytes[12..27],$plain)
    $stream = [IO.MemoryStream]::new($plain)
    [IO.Compression.ZipFile]::ExtractToDirectory($stream,$ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination))
} finally {
    if ($stream) { $stream.Dispose() }
    $aes.Dispose()
    [Array]::Clear($key)
    [Array]::Clear($plain)
}
