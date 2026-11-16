# Remove the hook registration on Windows. Stored data is left alone.
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

$py = $env:DEVHOOK_PYTHON
if (-not $py) {
  foreach ($candidate in @("python", "python3", "py")) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) { $py = $candidate; break }
  }
}
if (-not $py) { Write-Error "Python 3.9 or newer was not found."; exit 1 }

& $py -I (Join-Path $here "setup.py") uninstall
exit $LASTEXITCODE
