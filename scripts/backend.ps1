param(
    [ValidateSet("up", "rebuild", "stop", "status", "logs", "build")]
    [string]$Action = "status"
)
$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$compose = @("compose", "--project-directory", $repoRoot, "-f", (Join-Path $repoRoot "compose.yaml"))

# Warns when an image may be older than the files it is built from: the running containers then may
# still run old code. "up" never rebuilds or recreates on its own, because that drops every open game.
function Test-StaleImages {
    $sources = @{
        "api" = @("puzzlescript_interface/__init__.py", "puzzlescript_interface/api", "docker/backend/api.Dockerfile", "docker/backend/api.Dockerfile.dockerignore")
        "runtime" = @("puzzlescript_interface/runtime", "package.json", "package-lock.json", "docker/backend/runtime.Dockerfile", "docker/backend/runtime.Dockerfile.dockerignore")
    }
    foreach ($service in @("runtime", "api")) {
        try {
            $created = & docker image inspect -f "{{.Created}}" "puzzlescript-backend-$service" 2>$null
        } catch {
            $created = $null
        }
        if (-not $created) { continue }
        $builtAt = [DateTimeOffset]::Parse(($created -replace '\.\d+', '')).UtcDateTime
        $paths = $sources[$service] | ForEach-Object { Join-Path $repoRoot $_ }
        $newest = Get-ChildItem -LiteralPath $paths -Recurse -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -ne ".pyc" } |
            Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
        if ($null -ne $newest -and $newest.LastWriteTimeUtc -gt $builtAt) {
            Write-Warning "The $service image may be older than its sources ($($newest.FullName) changed after the build). Run scripts/backend.ps1 rebuild when no game is open (it drops all in-memory sessions)."
        }
    }
    $global:LASTEXITCODE = 0
}

switch ($Action) {
    "up" {
        Test-StaleImages
        & docker @compose up -d --no-recreate --wait --wait-timeout 120
    }
    "rebuild" { & docker @compose up -d --build --wait --wait-timeout 120 }
    "stop" { & docker @compose stop }
    "status" { & docker @compose ps -a }
    "logs" { & docker @compose logs --follow --tail 100 }
    "build" { & docker @compose build }
}
if ($LASTEXITCODE -ne 0) { throw "Backend '$Action' failed. Check that Docker Desktop is running and the ports are available." }
