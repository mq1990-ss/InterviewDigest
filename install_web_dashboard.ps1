# Register the local dashboard at logon. Does not launch model work.
$ErrorActionPreference = 'Stop'
$projectPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $projectPython)) { throw 'Project .venv is missing. Follow README setup first.' }
$script = Join-Path $PSScriptRoot 'web_dashboard.py'
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $projectPython -Argument ('-X utf8 "{0}" --no-browser' -f $script) -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'InterviewDigest_Dashboard' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Local editorial approval dashboard. No automatic drafting or posting.' -Force | Out-Null
Write-Host 'InterviewDigest_Dashboard installed for the current user logon.'
