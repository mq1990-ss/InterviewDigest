# Compatibility entry point; daily_plan.py owns subprocess logging and exit codes.
# Daily collection and topic plans only. Drafts require dashboard approval.
param([switch]$CollectOnly)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:HTTP_PROXY  = 'http://127.0.0.1:7899'
$env:HTTPS_PROXY = 'http://127.0.0.1:7899'
$env:NO_PROXY    = 'localhost,127.0.0.1,::1'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'

$logDir = Join-Path $PSScriptRoot 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ("daily_{0}.log" -f (Get-Date -Format 'yyyy-MM-dd_HHmmss'))
"=== Daily run $(Get-Date -Format o) ===" | Out-File -FilePath $log -Encoding utf8

$launcher = Get-Command 'py.exe' -ErrorAction SilentlyContinue
$projectPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (Test-Path -LiteralPath $projectPython) {
    $exePath = $projectPython
    $pyLauncher = $false
} elseif ($launcher) {
    $exePath = $launcher.Source
    $pyLauncher = $true
} else {
    $python = Get-Command 'python.exe' -ErrorAction Stop
    $exePath = $python.Source
    $pyLauncher = $false
}

function Invoke-PythonStep {
    param([string]$ScriptName, [string[]]$ExtraArgs = @())
    $scriptPath = Join-Path $PSScriptRoot $ScriptName
    if (-not (Test-Path -LiteralPath $scriptPath)) { throw "Missing script: $scriptPath" }
    $argsArray = @()
    if ($pyLauncher) { $argsArray += '-3' }
    $argsArray += @('-X', 'utf8', $scriptPath)
    $argsArray += $ExtraArgs
    ("START {0}: {1}" -f $ScriptName, (Get-Date -Format o)) | Out-File $log -Append -Encoding utf8
    # Invoke directly: Start-Process fails when inherited PATH keys differ in case.
    # The Python wrapper redirects its children's stderr into web_daily_*.log.
    & $exePath @argsArray | Out-File $log -Append -Encoding utf8
    $exitCode = $LASTEXITCODE
    ("END {0}: exit code {1}" -f $ScriptName, $exitCode) | Out-File $log -Append -Encoding utf8
    Write-Host "$ScriptName exit code: $exitCode"
    return $exitCode
}

if ($CollectOnly) {
    $resultCode = Invoke-PythonStep -ScriptName 'daily_plan.py' -ExtraArgs @('--collect-only')
} else {
    $resultCode = Invoke-PythonStep -ScriptName 'daily_plan.py' -ExtraArgs @('--max-plans','2')
}
if ($resultCode -ne 0) {
    'WARN: collection or topic planning failed; see log.' | Out-File $log -Append -Encoding utf8
}
Write-Host "Daily collection and topic planning finished. No drafts generated. Review log: $log"
exit $resultCode
