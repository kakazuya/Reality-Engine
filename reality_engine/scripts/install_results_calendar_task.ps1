param(
    [string]$Pythonw = '',
    [string]$WorkingDirectory = '',
    [string]$OutDir = 'D:\RealityEngine\results_calendar',
    [string]$TaskName = 'RealityEngine-ResultsCalendar',
    [string]$StartTime = '20:30',
    [switch]$CheckOnly,
    [switch]$Remove
)
# Install, inspect (-CheckOnly) or remove (-Remove) the hidden daily results calendar refresh task.
# Runs after RealityEngine-DailyIngest (default 20:30 IST). Interactive token: no stored password.
$ErrorActionPreference = 'Stop'

if (-not $Pythonw) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $Pythonw = $cmd.Source }
    else { $Pythonw = 'C:\Users\user1\AppData\Local\Programs\Python\Python314\pythonw.exe' }
}
if (-not $WorkingDirectory) {
    $WorkingDirectory = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
}
$ScriptPath = Join-Path $WorkingDirectory 'reality_engine\scripts\results_calendar.py'

$service = New-Object -ComObject Schedule.Service
$service.Connect()
$folder = $service.GetFolder('\')
if ($Remove) {
    try { $folder.DeleteTask($TaskName, 0); Write-Output "removed $TaskName" }
    catch { Write-Output "not installed: $TaskName" }
    return
}
if (!(Test-Path -LiteralPath $Pythonw)) { throw "Missing pythonw: $Pythonw" }
if (!(Test-Path -LiteralPath $ScriptPath)) { throw "Missing script: $ScriptPath" }
if ($StartTime -notmatch '^([01]\d|2[0-3]):[0-5]\d$') { throw "Invalid StartTime (expected HH:MM): $StartTime" }

$arguments = '-X utf8 -I -B "' + $ScriptPath + '" refresh --out "' + $OutDir + '"'
$task = $service.NewTask(0)
$task.RegistrationInfo.Description = 'Daily hidden refresh of the 894-company results calendar after RealityEngine-DailyIngest (20:30 IST).'
$task.Principal.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$task.Principal.LogonType = 3 # TASK_LOGON_INTERACTIVE_TOKEN (no stored password)
$task.Principal.RunLevel = 0  # TASK_RUNLEVEL_LUA
$task.Settings.Hidden = $true
$task.Settings.MultipleInstances = 2 # IgnoreNew
$task.Settings.ExecutionTimeLimit = 'PT10M'
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.StartWhenAvailable = $true

# Trigger 1: DailyTrigger (type 2) at StartTime IST every day.
$today = Get-Date
$boundary = Get-Date -Year $today.Year -Month $today.Month -Day $today.Day -Hour ([int]$StartTime.Split(':')[0]) -Minute ([int]$StartTime.Split(':')[1]) -Second 0
if ($boundary -le $today) { $boundary = $boundary.AddDays(1) }
$dailyTrigger = $task.Triggers.Create(2)
$dailyTrigger.Enabled = $true
$dailyTrigger.DaysInterval = 1
$dailyTrigger.StartBoundary = $boundary.ToString('yyyy-MM-ddTHH:mm:ss')

$action = $task.Actions.Create(0)
$action.Path = $Pythonw
$action.Arguments = $arguments
$action.WorkingDirectory = $WorkingDirectory

function Test-Definition($d) {
    $s = $d.Settings
    $a = $d.Actions.Item(1)
    if ($d.Triggers.Count -lt 1) { throw 'Missing daily trigger' }
    $t = $d.Triggers.Item(1)
    if ($t.Type -ne 2 -or $t.DaysInterval -ne 1 -or !$t.Enabled) {
        throw 'Unsafe daily trigger definition'
    }
    if (!$s.Hidden -or $s.MultipleInstances -ne 2 -or $s.ExecutionTimeLimit -ne 'PT10M' -or
        $s.DisallowStartIfOnBatteries -or $s.StopIfGoingOnBatteries -or !$s.StartWhenAvailable) {
        throw 'Unsafe results calendar task settings'
    }
    if ($a.Path -ne $Pythonw -or $a.Arguments -ne $arguments -or $a.WorkingDirectory -ne $WorkingDirectory) {
        throw 'Unsafe results calendar task action'
    }
}

Test-Definition $task
if ($CheckOnly) { Write-Output 'definition ok'; return }
$registered = $folder.RegisterTaskDefinition($TaskName, $task, 6, $task.Principal.UserId, $null, 3)
Test-Definition $registered.Definition
Write-Output "installed $TaskName"
