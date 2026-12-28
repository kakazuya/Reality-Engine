param(
    [string]$Pythonw = 'C:\RE\subq-night-20261221\.venv\Scripts\pythonw.exe',
    [string]$Script = 'C:\RE\Western\out\watch\pc_loss_watch.py',
    [string]$TaskName = 'RealityEnginePcLossWatch',
    [switch]$CheckOnly,
    [switch]$Remove
)
# Install, inspect or remove the hidden one-minute HP PC-loss watch (docs/COMMAND_STRUCTURE.md).
# Interactive token: needs a signed-in user after a restart.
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
$task.RegistrationInfo.Description = 'Watch Perfect_Machine from User2_HP every minute; hidden, writes only on state change.'
$task.Principal.UserId = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$task.Principal.LogonType = 3 # interactive token, no stored password
$task.Principal.RunLevel = 0
$task.Settings.Hidden = $true
$task.Settings.MultipleInstances = 2 # IgnoreNew
$task.Settings.ExecutionTimeLimit = 'PT2M'
$task.Settings.DisallowStartIfOnBatteries = $false
$task.Settings.StopIfGoingOnBatteries = $false
$task.Settings.StartWhenAvailable = $true
$trigger = $task.Triggers.Create(1)
$trigger.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
$trigger.Repetition.Interval = 'PT1M'
$action = $task.Actions.Create(0)
$action.Path = $Pythonw
$action.Arguments = $arguments
$action.WorkingDirectory = 'C:\RE\Western'
function Test-Definition($d) {
    $s = $d.Settings
    $a = $d.Actions.Item(1)
    if (!$s.Hidden -or $s.MultipleInstances -ne 2 -or $s.ExecutionTimeLimit -ne 'PT2M' -or
        $s.DisallowStartIfOnBatteries -or $s.StopIfGoingOnBatteries -or
        $d.Triggers.Item(1).Repetition.Interval -ne 'PT1M' -or
        $a.Path -ne $Pythonw -or $a.Arguments -ne $arguments) { throw 'Unsafe PC loss watch definition' }
}
Test-Definition $task
if ($CheckOnly) { Write-Output 'definition ok'; return }
$registered = $folder.RegisterTaskDefinition($TaskName, $task, 6, $task.Principal.UserId, $null, 3)
Test-Definition $registered.Definition
Write-Output "installed $TaskName"
