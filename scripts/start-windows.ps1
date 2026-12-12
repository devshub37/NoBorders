$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $RootDir

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    python -m venv .venv
    & ".\.venv\Scripts\pip.exe" install -e .
}

if ($args -contains "--cli") {
    $rest = $args | Where-Object { $_ -ne "--cli" }
    & ".\.venv\Scripts\python.exe" -m noborders.mac.cli --open @rest
} else {
    Start-Process -FilePath ".\.venv\Scripts\pythonw.exe" -ArgumentList @("-m", "noborders.windows.app") + $args -WindowStyle Hidden
}
