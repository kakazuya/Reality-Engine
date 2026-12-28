param(
    [string]$Pythonw = 'C:\Program Files\Python312\pythonw.exe',
    [string]$Script = 'D:\Eastern\reality_engine\scripts\msi_wifi_watchdog.py',
    [string]$WorkingDirectory = 'D:\Eastern',
    [string]$TaskName = 'RealityEngineMsiWifiWatch',
    [switch]$CheckOnly,
    [switch]$Remove
)
# Install, inspect (-CheckOnly) or remove (-Remove) the hidden pre-login MSI Wi-Fi recovery watchdog.
# Runs as NT AUTHORITY\SYSTEM (LogonType = 5, RunLevel = 1) so recovery executes BEFORE user logon
# after unattended Windows Update reboots. Triggers BOTH at boot (BootTrigger, type 8) AND every 2 min (PT2M).
$ErrorActionPreference = 'Stop'
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$folder = $service.GetFolder('\')
if ($Remove) {
    try { $folder.DeleteTask($TaskName, 0); Write-Output "removed $TaskName" }
    catch { Write-Output "not installed: $TaskName" }
    return
}
if (!(Test-Path -LiteralPath $Pythonw)) { throw "Missing pythonw: $Pythonw" }
if (!(Test-Path -LiteralPath $Script)) { throw "Missing script: $Script" }
$arguments = '-I -B "' + $Script + '" tick'
$task = $service.NewTask(0)
$task.RegistrationInfo.Description = 'Pre-login MSI Wi-Fi recovery watchdog (SYSTEM, boot + PT2M, hidden, approved profiles only).'
$task.Principal.UserId = 'NT AUTHORITY\SYSTEM'
$task.Principal.LogonType = 5 # TASK_LOGON_SERVICE_ACCOUNT (pre-login SYSTEM, never interactive 3)
$task.Principal.RunLevel = 1  # TASK_RUNLEVEL_HIGHEST
$task.Settings.Hidden = $true
$task.Settings.MultipleInstances = 2 # IgnoreNew
$task.Settings.ExecutionTimeLimit = 'PT1M'
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.StartWhenAvailable = $true

# Trigger 1: BootTrigger (type 8) - fires on startup before any user logs on.
$bootTrigger = $task.Triggers.Create(8)
$bootTrigger.Enabled = $true
$bootTrigger.Repetition.Interval = 'PT2M'

# Trigger 2: TimeTrigger (type 1) - repeats every 2 minutes continuously.
$repeatTrigger = $task.Triggers.Create(1)
$repeatTrigger.Enabled = $true
$repeatTrigger.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
$repeatTrigger.Repetition.Interval = 'PT2M'

$action = $task.Actions.Create(0)
$action.Path = $Pythonw
$action.Arguments = $arguments
$action.WorkingDirectory = $WorkingDirectory

function Test-Definition($d) {
    $p = $d.Principal
    $s = $d.Settings
    $a = $d.Actions.Item(1)
    $hasBoot = $false
    $hasPt2m = $false
    for ($i = 1; $i -le $d.Triggers.Count; $i++) {
        $t = $d.Triggers.Item($i)
        if ($t.Type -eq 8) { $hasBoot = $true }
        if ($t.Repetition -and $t.Repetition.Interval -eq 'PT2M') { $hasPt2m = $true }
    }
    if ($p.UserId -notin @('NT AUTHORITY\SYSTEM', 'SYSTEM')) {
        throw "Unsafe principal UserId: $($p.UserId)"
    }
    if ($p.LogonType -ne 5) {
        throw "Unsafe principal LogonType: $($p.LogonType) (expected 5 for SYSTEM pre-login)"
    }
    if ($p.RunLevel -ne 1) {
        throw "Unsafe principal RunLevel: $($p.RunLevel) (expected 1)"
    }
    if (!$s.Hidden -or $s.MultipleInstances -ne 2 -or $s.ExecutionTimeLimit -ne 'PT1M' -or
        $s.DisallowStartIfOnBatteries -or $s.StopIfGoingOnBatteries -or !$s.StartWhenAvailable) {
        throw 'Unsafe MSI Wi-Fi watchdog settings'
    }
    if (!$hasBoot) { throw 'Missing BootTrigger (type 8)' }
    if (!$hasPt2m) { throw 'Missing PT2M repetition trigger' }
    if ($a.Path -ne $Pythonw -or $a.Arguments -ne $arguments) {
        throw 'Unsafe MSI Wi-Fi watchdog action'
    }
}

Test-Definition $task
if ($CheckOnly) { Write-Output 'definition ok'; return }
$registered = $folder.RegisterTaskDefinition($TaskName, $task, 6, 'NT AUTHORITY\SYSTEM', $null, 5)
Test-Definition $registered.Definition
Write-Output "installed $TaskName"
