# Register the hook on Windows with every coding tool found on this machine.
#
#   .\install.ps1                      every tool found
#   .\install.ps1 -Light               skip the highest-frequency event
#   .\install.ps1 -Tool cursor         one tool only
#   .\install.ps1 -Tool claude,codex   two of them
param(
  [switch]$Light,
  [string[]]$Tool
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

$py = $env:DEVHOOK_PYTHON
if (-not $py) {
  foreach ($candidate in @("python", "python3", "py")) {
    if (Get-Command $candidate -ErrorAction SilentlyContinue) { $py = $candidate; break }
  }
}
if (-not $py) { Write-Error "Python 3.9 or newer was not found."; exit 1 }

$argv = @("-I", (Join-Path $here "setup.py"), "install")
if ($Light) { $argv += "--light" }
foreach ($t in $Tool) { $argv += "--tool=$t" }
& $py @argv
exit $LASTEXITCODE
