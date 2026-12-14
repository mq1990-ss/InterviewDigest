param([switch]$NoBrowser, [int]$Port = 0)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$dashboardPath = [regex]::Escape((Join-Path $PSScriptRoot 'web_dashboard.py'))
$checkPorts = if ($Port -gt 0) { @($Port) } else { @(8876) + (18876..18895) }

foreach ($p in $checkPorts) {
    $listeners = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort $p -State Listen -ErrorAction SilentlyContinue
    if (-not $listeners) { continue }
    $procId = $listeners[0].OwningProcess
    $serverProcess = Get-CimInstance Win32_Process -Filter "ProcessId=$procId" -ErrorAction SilentlyContinue
    if (-not $serverProcess -or ($serverProcess.CommandLine -notmatch $dashboardPath)) {
        if ($Port -gt 0) {
            throw "Port $p is not running this project dashboard. No process was stopped."
        }
        continue
    }
    $isBusy = $false
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$p/health" -TimeoutSec 5
        $isBusy = [bool]$health.busy
    } catch {
        $page = Invoke-WebRequest -Uri "http://127.0.0.1:$p/" -UseBasicParsing -TimeoutSec 10
        $idleLabel = [string]::Concat([char]0x4efb,[char]0x52a1,[char]0x72b6,[char]0x6001,[char]0xff1a,[char]0x7a7a,[char]0x95f2)
        $isBusy = -not $page.Content.Contains($idleLabel)
    }
    if ($isBusy) {
        throw "Dashboard on port $p is busy. Wait for the current task before restarting."
    }
    & taskkill.exe /PID $procId /F
    if ($LASTEXITCODE -ne 0) {
        throw "Could not stop the idle dashboard on port $p. No new server was started."
    }
    Start-Sleep -Milliseconds 500
}

Write-Host 'Starting InterviewDigest. Keep this window open; Ctrl+C stops the dashboard.'
$dashboardArgs = @()
if ($NoBrowser) { $dashboardArgs += '--no-browser' }
if ($Port -gt 0) { $dashboardArgs += @('--port', "$Port") }
& "$PSScriptRoot\.venv\Scripts\python.exe" -X utf8 -B "$PSScriptRoot\web_dashboard.py" @dashboardArgs
exit $LASTEXITCODE
