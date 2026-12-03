param(
    [int]$Port = 18765,
    [string]$Python = 'python'
)
$ErrorActionPreference = 'Stop'
& $Python (Join-Path $PSScriptRoot 'app.py') --port $Port
exit $LASTEXITCODE
