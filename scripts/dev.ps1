# Compatibility entry point; delegates to the one-click launcher.
$ErrorActionPreference = "Stop"
& (Join-Path $PSScriptRoot "open-clipper.ps1")
if ($?) { exit 0 } else { exit 1 }
