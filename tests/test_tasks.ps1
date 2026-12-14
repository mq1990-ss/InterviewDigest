# Offline installer contract test: these functions replace all scheduler operations.
$ErrorActionPreference = 'Stop'
function New-ScheduledTaskAction { param($Execute,$Argument,$WorkingDirectory) return @{Execute=$Execute;Arguments=$Argument;WorkingDirectory=$WorkingDirectory} }
function New-ScheduledTaskTrigger { param([switch]$Daily,$At,[switch]$AtLogOn,$User) return @{Daily=$Daily.IsPresent;At=$At;AtLogOn=$AtLogOn.IsPresent;User=$User} }
function New-ScheduledTaskPrincipal { param($UserId,$LogonType,$RunLevel) return @{UserId=$UserId;LogonType=$LogonType;RunLevel=$RunLevel} }
function New-ScheduledTaskSettingsSet { param([switch]$StartWhenAvailable,$ExecutionTimeLimit,$MultipleInstances) return @{ExecutionTimeLimit=$ExecutionTimeLimit;MultipleInstances=$MultipleInstances} }
function Register-ScheduledTask {
    param($TaskName,$Action,$Trigger,$Principal,$Settings,$Description,[switch]$Force)
    $global:interviewDigestTestTask = @{Name=$TaskName;Action=$Action;Trigger=$Trigger;Principal=$Principal;Settings=$Settings}
}
$root = Split-Path $PSScriptRoot -Parent
& (Join-Path $root 'install_task.ps1')
$captured = $global:interviewDigestTestTask
if ($captured.Name -ne 'InterviewDigest_OpenCode' -or $captured.Trigger.At -ne '10:00' -or -not $captured.Trigger.Daily) { throw 'Wrong daily task name or trigger' }
if ($captured.Action.Arguments -notmatch 'daily_plan.py" --max-plans 2$') { throw 'Daily task must only collect and plan' }
if ($captured.Action.Execute -ne (Join-Path $root '.venv\Scripts\python.exe')) { throw 'Wrong interpreter' }
if ($captured.Principal.LogonType -ne 'Interactive' -or $captured.Settings.MultipleInstances -ne 'IgnoreNew') { throw 'Wrong task settings' }
& (Join-Path $root 'install_web_dashboard.ps1')
$captured = $global:interviewDigestTestTask
if ($captured.Name -ne 'InterviewDigest_Dashboard' -or -not $captured.Trigger.AtLogOn) { throw 'Wrong dashboard trigger' }
if ($captured.Action.Arguments -notmatch 'web_dashboard.py" --no-browser$') { throw 'Wrong dashboard command' }
if ($captured.Settings.ExecutionTimeLimit -ne [TimeSpan]::Zero) { throw 'Dashboard must not expire after a fixed run duration' }
Write-Output 'PASS: daily and dashboard installer contracts; no scheduled tasks were changed.'
