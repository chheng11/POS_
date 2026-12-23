param(
    [int]$Port = 8765,
    [string]$Bind = "127.0.0.1",
    [string]$Database = ""
)

$ErrorActionPreference = "Stop"

$python = $null
$pythonPrefix = @()
if ($env:POS_PYTHON) {
    $python = $env:POS_PYTHON
} elseif (Get-Command py -ErrorAction SilentlyContinue) {
    $python = "py"
    $pythonPrefix = @("-3")
} elseif (Get-Command python -ErrorAction SilentlyContinue) {
    $python = "python"
}

if (-not $python) {
    Write-Error "Python 3.10+ was not found. Install it from python.org or set POS_PYTHON to its full path."
    exit 1
}

$appArgs = @("-u", "app.py", "--host", $Bind, "--port", "$Port")
if ($Database) {
    $appArgs += @("--db", $Database)
}

Write-Host "Starting Page & Parcel POS on http://127.0.0.1:$Port ..."
& $python @pythonPrefix @appArgs
exit $LASTEXITCODE
