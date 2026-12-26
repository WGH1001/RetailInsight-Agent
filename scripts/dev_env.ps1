<#
.SYNOPSIS
RetailInsight-Agent local Windows Docker one-click lifecycle & port collision manager.

.DESCRIPTION
Manages the unified single docker-compose.yml stack on Windows hosts:
- up     : Probes default ports (NGINX_HTTP_PORT=8085, POSTGRES_PORT=15435), automatically increments
           on port conflict while strictly skipping forbidden ports (80, 8081), writes resolved ports
           and synchronized CORS_ALLOWED_ORIGINS into .env, ensures ./data bind directories exist,
           and launches postgres + app + nginx via docker compose up -d.
- down   : Stops and removes containers (preserves ./data/pgdata and ./data/app-data).
- status : Prints container status, /health probe, and the 5-project port allocation table.
- logs   : Tails docker compose logs for the selected service (default: app).
- check  : Static validation of single docker-compose.yml, pinned version tags, 127.0.0.1 PG bind,
           .env templates (zero inline # comments), forbidden port 8081 absence, and live port table.
#>
param(
    [Parameter(Mandatory = $false)]
    [ValidateSet("up", "down", "status", "logs", "check")]
    [string]$Action = "status",

    [string]$Service = "app",
    [switch]$Build,
    [switch]$ResetPorts
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path
$ComposeFile = Join-Path $RepoRoot "docker-compose.yml"
$EnvFile = Join-Path $RepoRoot ".env"
$EnvTemplate = Join-Path $RepoRoot ".env.example"

$DefaultNginxPort = 8085
$DefaultPostgresPort = 15435
$ForbiddenPorts = @(80, 8081)

function New-RandomHex {
    param([int]$ByteCount = 24)
    $bytes = New-Object byte[] $ByteCount
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    return ([System.BitConverter]::ToString($bytes) -replace "-", "").ToLowerInvariant()
}

function Get-ListeningPortInfo {
    param([int]$Port)

    $procId = $null
    try {
        $conns = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
        if ($conns.Count -gt 0) {
            $procId = [int]$conns[0].OwningProcess
        }
    } catch {
        $procId = $null
    }

    if ($null -eq $procId) {
        $lines = @(netstat -ano -p TCP 2>$null)
        foreach ($line in $lines) {
            if ($line -match "^\s*TCP\s+\S+:(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$") {
                if ([int]$matches[1] -eq $Port) {
                    $procId = [int]$matches[2]
                    break
                }
            }
        }
    }

    if ($null -eq $procId) {
        return [pscustomobject]@{
            Port        = $Port
            Listening   = $false
            ProcessId   = $null
            ProcessName = ""
        }
    }

    $procName = "unknown"
    try {
        $p = Get-Process -Id $procId -ErrorAction SilentlyContinue
        if ($null -ne $p) {
            $procName = $p.ProcessName
        }
    } catch {
        $procName = "unknown"
    }

    return [pscustomobject]@{
        Port        = $Port
        Listening   = $true
        ProcessId   = $procId
        ProcessName = $procName
    }
}

function Get-ContainerHostPort {
    param(
        [string]$ContainerName,
        [string]$ContainerPortProto
    )
    try {
        $raw = & docker port $ContainerName $ContainerPortProto 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw) {
            foreach ($line in @($raw)) {
                if ($line -match ":(\d+)\s*$") {
                    return [int]$matches[1]
                }
            }
        }
    } catch {
        return $null
    }
    return $null
}

function Find-FreePort {
    param(
        [int]$StartPort,
        [int[]]$ExcludePorts = @(),
        [int]$OwnedRunningPort = 0
    )

    $candidate = $StartPort
    for ($i = 0; $i -lt 500; $i++) {
        if ($ForbiddenPorts -contains $candidate -or $ExcludePorts -contains $candidate) {
            $candidate += 1
            continue
        }
        if ($OwnedRunningPort -gt 0 -and $candidate -eq $OwnedRunningPort) {
            return $candidate
        }
        $info = Get-ListeningPortInfo -Port $candidate
        if (-not $info.Listening) {
            return $candidate
        }
        $candidate += 1
    }
    throw "Unable to find a free port starting from $StartPort"
}

function Read-DotEnvMap {
    param([string]$Path)
    $map = @{}
    if (-not (Test-Path -LiteralPath $Path)) {
        return $map
    }
    foreach ($raw in (Get-Content -LiteralPath $Path -Encoding UTF8)) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith("#")) { continue }
        $idx = $line.IndexOf("=")
        if ($idx -lt 1) { continue }
        $k = $line.Substring(0, $idx).Trim()
        $v = $line.Substring($idx + 1).Trim()
        $map[$k] = $v
    }
    return $map
}

function Set-DotEnvKey {
    param(
        [string]$Path,
        [string]$Key,
        [string]$Value
    )
    $lines = @()
    if (Test-Path -LiteralPath $Path) {
        $lines = @(Get-Content -LiteralPath $Path -Encoding UTF8)
    }
    $found = $false
    $updated = New-Object System.Collections.Generic.List[string]
    foreach ($ln in $lines) {
        if ($ln -match ("^\s*" + [regex]::Escape($Key) + "=")) {
            $updated.Add("${Key}=${Value}")
            $found = $true
        } else {
            $updated.Add($ln)
        }
    }
    if (-not $found) {
        $updated.Add("${Key}=${Value}")
    }
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, (($updated -join "`n") + "`n"), $utf8NoBom)
}

function Show-PortTable {
    $specs = @(
        @{ Port = 8085; Role = "RetailInsight-Agent Docker Nginx (default)" },
        @{ Port = 15435; Role = "RetailInsight-Agent Docker PG16 (127.0.0.1 only)" },
        @{ Port = 8015; Role = "RetailInsight-Agent bare-metal uvicorn (dev)" },
        @{ Port = 5175; Role = "RetailInsight-Agent bare-metal Vite (dev)" },
        @{ Port = 8079; Role = "Contract-Review-Agent (external)" },
        @{ Port = 15431; Role = "Contract-Review-Agent PG (external)" },
        @{ Port = 8000; Role = "BidGuard-Agent (external)" },
        @{ Port = 15432; Role = "BidGuard-Agent PG (external)" },
        @{ Port = 8080; Role = "WebOperon-Agent Docker Nginx (external)" },
        @{ Port = 15433; Role = "WebOperon-Agent PG (external)" },
        @{ Port = 8084; Role = "CeHeng-Agent (external)" },
        @{ Port = 15434; Role = "CeHeng-Agent PG (external)" },
        @{ Port = 80; Role = "FORBIDDEN on Windows host (HTTP.sys; Linux prod only)" },
        @{ Port = 8081; Role = "FORBIDDEN globally (VMware NAT)" }
    )
    Write-Host ""
    Write-Host ("{0,-8} {1,-11} {2,-8} {3,-18} {4}" -f "PORT", "STATUS", "PID", "PROCESS", "ALLOCATION")
    Write-Host ("{0,-8} {1,-11} {2,-8} {3,-18} {4}" -f "----", "------", "---", "-------", "----------")
    foreach ($spec in $specs) {
        $info = Get-ListeningPortInfo -Port $spec.Port
        $statusStr = if ($info.Listening) { "LISTENING" } else { "FREE" }
        $pidStr = if ($null -ne $info.ProcessId) { "$($info.ProcessId)" } else { "-" }
        $nameStr = if ($info.ProcessName) { $info.ProcessName } else { "-" }
        Write-Host ("{0,-8} {1,-11} {2,-8} {3,-18} {4}" -f $spec.Port, $statusStr, $pidStr, $nameStr, $spec.Role)
    }
    Write-Host ""
}

function Invoke-CheckAction {
    $errors = New-Object System.Collections.Generic.List[string]
    $prodCompose = Join-Path $RepoRoot "docker-compose.prod.yml"
    if (Test-Path -LiteralPath $prodCompose) {
        $errors.Add("Single-compose violation: docker-compose.prod.yml must not exist.")
    }
    if (-not (Test-Path -LiteralPath $ComposeFile)) {
        $errors.Add("Missing docker-compose.yml.")
    } else {
        $composeRaw = Get-Content -LiteralPath $ComposeFile -Raw -Encoding UTF8
        if ($composeRaw -notmatch '127\.0\.0\.1:\$\{POSTGRES_PORT:-15435\}:5432') {
            $errors.Add("docker-compose.yml must bind PostgreSQL strictly to 127.0.0.1:${POSTGRES_PORT:-15435}:5432.")
        }
        if ($composeRaw -notmatch '\$\{NGINX_HTTP_PORT:-8085\}:80') {
            $errors.Add("docker-compose.yml must default NGINX_HTTP_PORT to 8085.")
        }
        foreach ($ln in (Get-Content -LiteralPath $ComposeFile -Encoding UTF8)) {
            $active = ($ln -split "#", 2)[0]
            if ($active -match ':latest\b') {
                $errors.Add("docker-compose.yml must not use :latest image tag: $active")
            }
            if ($active -match "(?<![0-9])8081(?![0-9])") {
                $errors.Add("Forbidden port 8081 found in active docker-compose.yml line: $active")
            }
        }
    }

    foreach ($tpl in @($EnvTemplate, (Join-Path $RepoRoot "deploy\.env.docker.example"))) {
        if (-not (Test-Path -LiteralPath $tpl)) {
            $errors.Add("Missing env template: $tpl")
            continue
        }
        $lnNo = 0
        foreach ($ln in (Get-Content -LiteralPath $tpl -Encoding UTF8)) {
            $lnNo += 1
            $trimmed = $ln.Trim()
            if (-not $trimmed -or $trimmed.StartsWith("#")) { continue }
            if ($trimmed -match "^[A-Za-z0-9_]+=.*#") {
                $errors.Add("Inline # comment found in ${tpl}:${lnNo}")
            }
            if ($trimmed -match "(?<![0-9])8081(?![0-9])") {
                $errors.Add("Forbidden port 8081 found in ${tpl}:${lnNo}")
            }
        }
    }

    Show-PortTable
    if ($errors.Count -gt 0) {
        foreach ($e in $errors) { Write-Host "[FAIL] $e" }
        return 1
    }
    Write-Host "[OK] Static single-compose, port baseline (8085/15435/8015/5175), and .env template checks passed."
    return 0
}

function Invoke-UpAction {
    if (-not (Test-Path -LiteralPath $EnvFile)) {
        Copy-Item -LiteralPath $EnvTemplate -Destination $EnvFile -Force
        Write-Host "[INFO] Created .env from .env.example."
    }

    $envMap = Read-DotEnvMap -Path $EnvFile
    if ([string]::IsNullOrWhiteSpace($envMap["POSTGRES_PASSWORD"])) {
        Set-DotEnvKey -Path $EnvFile -Key "POSTGRES_PASSWORD" -Value (New-RandomHex -ByteCount 24)
    }
    if ([string]::IsNullOrWhiteSpace($envMap["VAULT_MASTER_KEY"])) {
        Set-DotEnvKey -Path $EnvFile -Key "VAULT_MASTER_KEY" -Value (New-RandomHex -ByteCount 32)
    }
    if ([string]::IsNullOrWhiteSpace($envMap["JWT_SECRET_KEY"])) {
        Set-DotEnvKey -Path $EnvFile -Key "JWT_SECRET_KEY" -Value (New-RandomHex -ByteCount 32)
    }
    if ([string]::IsNullOrWhiteSpace($envMap["PII_HASH_SALT"]) -or $envMap["PII_HASH_SALT"] -eq "retailinsight-dev-salt-change-me") {
        Set-DotEnvKey -Path $EnvFile -Key "PII_HASH_SALT" -Value (New-RandomHex -ByteCount 24)
    }
    if ([string]::IsNullOrWhiteSpace($envMap["BOOTSTRAP_ADMIN_PASSWORD"])) {
        Set-DotEnvKey -Path $EnvFile -Key "BOOTSTRAP_ADMIN_PASSWORD" -Value "Admin#2026"
    }

    $envMap = Read-DotEnvMap -Path $EnvFile
    $startNginx = $DefaultNginxPort
    $startPg = $DefaultPostgresPort
    if (-not $ResetPorts) {
        if ($envMap["NGINX_HTTP_PORT"] -match "^\d+$") { $startNginx = [int]$envMap["NGINX_HTTP_PORT"] }
        if ($envMap["POSTGRES_PORT"] -match "^\d+$") { $startPg = [int]$envMap["POSTGRES_PORT"] }
    }

    $runningNginxPort = Get-ContainerHostPort -ContainerName "retailinsight-nginx" -ContainerPortProto "80/tcp"
    $runningPgPort = Get-ContainerHostPort -ContainerName "retailinsight-postgres" -ContainerPortProto "5432/tcp"

    $resolvedNginx = Find-FreePort -StartPort $startNginx -OwnedRunningPort ([int]($runningNginxPort -as [int]))
    $resolvedPg = Find-FreePort -StartPort $startPg -ExcludePorts @($resolvedNginx) -OwnedRunningPort ([int]($runningPgPort -as [int]))

    Set-DotEnvKey -Path $EnvFile -Key "NGINX_HTTP_PORT" -Value "$resolvedNginx"
    Set-DotEnvKey -Path $EnvFile -Key "POSTGRES_PORT" -Value "$resolvedPg"

    $corsList = @(
        "http://127.0.0.1:$resolvedNginx",
        "http://localhost:$resolvedNginx",
        "http://127.0.0.1:5175",
        "http://localhost:5175"
    ) -join ","
    Set-DotEnvKey -Path $EnvFile -Key "CORS_ALLOWED_ORIGINS" -Value $corsList

    New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "data\pgdata") | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "data\app-data\snapshots") | Out-Null

    Write-Host "[INFO] Resolved ports -> NGINX_HTTP_PORT=$resolvedNginx, POSTGRES_PORT=$resolvedPg (127.0.0.1 only)"
    Write-Host "[INFO] Updated .env and CORS_ALLOWED_ORIGINS=$corsList"

    Push-Location $RepoRoot
    try {
        $argsList = @("compose", "-f", "docker-compose.yml", "up", "-d")
        if ($Build) { $argsList += "--build" }
        & docker @argsList | Out-Host
        $composeExit = $LASTEXITCODE
        if ($composeExit -ne 0) {
            Write-Host "[FAIL] docker compose up failed with exit code $composeExit"
            return $composeExit
        }
        Write-Host "[INFO] Waiting for http://127.0.0.1:$resolvedNginx/health (up to 90s)..."
        $healthy = $false
        $healthBody = ""
        for ($i = 0; $i -lt 30; $i++) {
            try {
                $resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$resolvedNginx/health" -TimeoutSec 3 -ErrorAction Stop
                if ($resp.StatusCode -eq 200) {
                    $healthy = $true
                    $healthBody = $resp.Content
                    break
                }
            } catch {
                Start-Sleep -Seconds 3
            }
        }
        if (-not $healthy) {
            Write-Host "[FAIL] Health probe timed out at http://127.0.0.1:$resolvedNginx/health"
            return 1
        }
        Write-Host "[OK] RetailInsight-Agent is ready at http://127.0.0.1:$resolvedNginx -> $healthBody"
        return 0
    } finally {
        Pop-Location
    }
}

function Invoke-DownAction {
    Push-Location $RepoRoot
    try {
        & docker compose -f docker-compose.yml down | Out-Host
        return $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

function Invoke-StatusAction {
    $envMap = Read-DotEnvMap -Path $EnvFile
    $nginxPort = if ($envMap["NGINX_HTTP_PORT"] -match "^\d+$") { [int]$envMap["NGINX_HTTP_PORT"] } else { $DefaultNginxPort }
    Push-Location $RepoRoot
    try {
        & docker compose -f docker-compose.yml ps 2>$null | Out-Host
    } finally {
        Pop-Location
    }
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$nginxPort/health" -TimeoutSec 3 -ErrorAction Stop
        Write-Host "[OK] http://127.0.0.1:$nginxPort/health -> HTTP $($resp.StatusCode) $($resp.Content)"
    } catch {
        Write-Host "[INFO] http://127.0.0.1:$nginxPort/health is currently unreachable."
    }
    Show-PortTable
    return 0
}

function Invoke-LogsAction {
    Push-Location $RepoRoot
    try {
        & docker compose -f docker-compose.yml logs -f --tail=100 $Service | Out-Host
        return $LASTEXITCODE
    } finally {
        Pop-Location
    }
}

$code = 0
switch ($Action) {
    "up"     { $code = Invoke-UpAction }
    "down"   { $code = Invoke-DownAction }
    "status" { $code = Invoke-StatusAction }
    "logs"   { $code = Invoke-LogsAction }
    "check"  { $code = Invoke-CheckAction }
}
exit $code
