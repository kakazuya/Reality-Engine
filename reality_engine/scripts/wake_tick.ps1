# OS-task action for RealityEngineCommandWake (docs/COMMAND_STRUCTURE.md).
# The task calls this file; no quoting lives in the task XML.
$ErrorActionPreference = "Continue"
if (-not $env:REALITY_WAKE_ROOT) {
    $env:REALITY_WAKE_ROOT = "D:/RealityEngine/controller/command/wake_shadow"
}
& python -I -B "$PSScriptRoot/command_wake.py" run
exit $LASTEXITCODE
