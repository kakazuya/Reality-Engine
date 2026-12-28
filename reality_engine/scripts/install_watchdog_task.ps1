param([string]$Root = (Resolve-Path "$PSScriptRoot/../..").Path, [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$name = 'RealityEngineResourceWatchdog'
$scripts = Join-Path $Root 'reality_engine/scripts'
$wrapper = (Resolve-Path (Join-Path $scripts 'run_hidden.vbs')).Path
$cmd = (Resolve-Path (Join-Path $scripts 'run_resource_watchdog.cmd')).Path
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$task = $service.NewTask(0)
$task.RegistrationInfo.Description = 'Recover the resource watchdog every five minutes. Wait for the hidden wrapper.'
$task.Principal.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$task.Principal.LogonType = 3 # interactive token, no stored password
$task.Principal.RunLevel = 0
$task.Settings.Hidden = $true
$task.Settings.MultipleInstances = 2 # IgnoreNew
$task.Settings.ExecutionTimeLimit = 'PT0S'
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.StartWhenAvailable = $true
$trigger = $task.Triggers.Create(1)
$trigger.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
$trigger.Repetition.Interval = 'PT5M'
$action = $task.Actions.Create(0)
$action.Path = Join-Path $env:SystemRoot 'System32\wscript.exe'
$action.Arguments = '//B //NoLogo "' + $wrapper + '" "' + $cmd + '"'
$action.WorkingDirectory = $Root
function Test-WatchdogDefinition($Definition) {
    $s = $Definition.Settings
    $a = $Definition.Actions.Item(1)
    if (!$s.Hidden -or $s.MultipleInstances -ne 2 -or $s.ExecutionTimeLimit -ne 'PT0S' -or
        $s.DisallowStartIfOnBatteries -or $s.StopIfGoingOnBatteries -or
        $Definition.Triggers.Item(1).Repetition.Interval -ne 'PT5M' -or
        $a.Path -ne $action.Path -or $a.Arguments -ne $action.Arguments) { throw 'Unsafe watchdog definition' }
}
Test-WatchdogDefinition $task
if ($CheckOnly) { return }
$folder = $service.GetFolder('\')
# TASK_CREATE only. Never replace or stop a task owned by someone else.
$registered = $folder.RegisterTaskDefinition($name, $task, 2, $task.Principal.UserId, $null, 3)
Test-WatchdogDefinition $registered.Definition
$null = $registered.Run($null)
