# SSH tunnel for the self-hosted vLLM on vast.ai: localhost:18100 -> instance 127.0.0.1:18000.
# Reconnects until stopped. Docker game containers reach it at host.docker.internal:18100.
# Host and port default to the rental recorded by scripts/vast/campaign.py (output/vast/instance.json).
# The SSH key is _local/vast/vastai_ed25519 (gitignored); the old ~/.ssh/vastai_ed25519 still works, with a warning.
#   Start: Start-Process powershell -WindowStyle Hidden -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','scripts\vast-tunnel.ps1'
#   Stop:  Get-CimInstance Win32_Process | ? CommandLine -match 'vast-tunnel|18100:127.0.0.1:18000' | % { Stop-Process -Id $_.ProcessId -Force }
param([string]$HostName = "", [int]$Port = 0, [int]$LocalPort = 18100)
$root = Split-Path -Parent $PSScriptRoot
if (-not $HostName -or -not $Port) {
    $state = Join-Path $root "output\vast\instance.json"
    if (-not (Test-Path $state)) { throw "No -HostName/-Port given and no rental recorded in $state" }
    $instance = Get-Content $state -Raw | ConvertFrom-Json
    if (-not $HostName) { $HostName = $instance.host }
    if (-not $Port) { $Port = [int]$instance.port }
    if (-not $HostName -or -not $Port) { throw "$state has no host/port yet (run campaign.py setup), or pass -HostName and -Port" }
}
$key = Join-Path $root "_local\vast\vastai_ed25519"
if (-not (Test-Path $key) -and (Test-Path "$env:USERPROFILE\.ssh\vastai_ed25519")) {
    Write-Warning "using $env:USERPROFILE\.ssh\vastai_ed25519; move it to $key (gitignored)"
    $key = "$env:USERPROFILE\.ssh\vastai_ed25519"
}
while ($true) {
    ssh -i $key -p $Port -N -L "127.0.0.1:${LocalPort}:127.0.0.1:18000" `
        -o ServerAliveInterval=15 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes -o BatchMode=yes `
        -o StrictHostKeyChecking=accept-new "root@$HostName"
    Start-Sleep -Seconds 5
}
