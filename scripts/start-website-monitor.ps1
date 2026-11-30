# Extra host names (comma-separated) the workbench API accepts changes from. start-workbench.ps1 already
# adds this machine's Tailscale DNS name; pass -AllowedHosts or set WORKBENCH_ALLOWED_HOSTS for others.
param([string]$AllowedHosts = $env:WORKBENCH_ALLOWED_HOSTS)

$ErrorActionPreference = "Continue"

$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$workbenchPath = Join-Path $repoRoot "scripts\start-workbench.ps1"

if (-not (Test-Path -LiteralPath $workbenchPath)) {
    throw "Workbench launcher is missing at $workbenchPath"
}

Set-Location -LiteralPath $repoRoot
if ($AllowedHosts) { $env:WORKBENCH_ALLOWED_HOSTS = $AllowedHosts }
$Host.UI.RawUI.WindowTitle = "PuzzleScript Workbench - keep this terminal open"

# Replace the temporary hidden scheduled instance when this visible launcher starts.
$scheduledTask = Get-ScheduledTask -TaskName "PuzzleScript AVO Website" -ErrorAction SilentlyContinue
if ($scheduledTask.State -eq "Running") {
    Stop-ScheduledTask -TaskName $scheduledTask.TaskName
    $deadline = (Get-Date).AddSeconds(10)
    do {
        $listener = Get-NetTCPConnection -LocalPort 5173 -State Listen -ErrorAction SilentlyContinue |
            Where-Object LocalAddress -eq "127.0.0.1" |
            Select-Object -First 1
        if (-not $listener) {
            break
        }
        Start-Sleep -Milliseconds 250
    } while ((Get-Date) -lt $deadline)
}

Write-Host "Checking the PuzzleScript website, workbench API, and game services." -ForegroundColor Green
Write-Host "The Workbench launcher will print the URLs after its health checks pass."
Write-Host "Keep this terminal open; missing services will be started automatically."

while ($true) {
    try {
        & $workbenchPath
    } catch {
        Write-Host "Workbench failed: $($_.Exception.Message)" -ForegroundColor Red
    }
    Write-Host "Workbench stopped; restarting in 2 seconds..." -ForegroundColor Yellow
    Start-Sleep -Seconds 2
}
