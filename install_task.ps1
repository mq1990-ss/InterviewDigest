# Register once. Requires Windows Task Scheduler and an interactive logon.
param([string]$At = '10:00')
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'daily_plan.py'
$projectPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) { throw 'Project .venv is missing. Follow README setup first.' }
$action = New-ScheduledTaskAction -Execute $projectPython -Argument ('-X utf8 "{0}" --max-plans 2' -f $script) -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Daily -At $At
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'InterviewDigest_OpenCode' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Daily transcript collection and topic plans only. Drafts require manual approval. No posting.' -Force | Out-Null
Write-Host "Scheduled task installed: InterviewDigest_OpenCode at $At (computer local time); only when logged in."
