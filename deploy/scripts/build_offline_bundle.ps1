# -*- coding: utf-8 -*-
<#
.SYNOPSIS
Build cross-architecture (linux/amd64) offline deployment bundle for RetailInsight-Agent.

.DESCRIPTION
Reads APP_VERSION from backend/version.py, verifies strict version alignment across
frontend/package.json, docker-compose.yml, and install.sh, builds linux/amd64 images,
saves tarballs, generates SHA256SUMS, and creates dist/retailinsight-deploy-<version>.tar.gz.
#>
param(
    [string]$OutDir = "",
    [switch]$SkipArchive
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$VersionFile = Join-Path $RepoRoot "backend\version.py"
$VersionText = [System.IO.File]::ReadAllText($VersionFile, [System.Text.Encoding]::UTF8)
$VersionMatch = [regex]::Match($VersionText, '(?m)^\s*APP_VERSION(?:\s*:\s*str)?\s*=\s*["'']([^"'']+)["'']')
if (-not $VersionMatch.Success) {
    throw "Failed to parse APP_VERSION from backend/version.py"
}
$AppVersion = $VersionMatch.Groups[1].Value

# Fail-closed version alignment checks across all 4 release artifacts
$PkgJson = Get-Content -LiteralPath (Join-Path $RepoRoot "frontend\package.json") -Raw -Encoding UTF8 | ConvertFrom-Json
if ($PkgJson.version -ne $AppVersion) {
    throw "Version mismatch: frontend/package.json ($($PkgJson.version)) != backend/version.py ($AppVersion)"
}
$ComposeText = [System.IO.File]::ReadAllText((Join-Path $RepoRoot "docker-compose.yml"), [System.Text.Encoding]::UTF8)
if ($ComposeText -notmatch ("retailinsight-app:" + [regex]::Escape($AppVersion)) -or $ComposeText -notmatch ("retailinsight-nginx:" + [regex]::Escape($AppVersion))) {
    throw "Version mismatch: docker-compose.yml image tags must match APP_VERSION=$AppVersion"
}
$InstallText = [System.IO.File]::ReadAllText((Join-Path $RepoRoot "install.sh"), [System.Text.Encoding]::UTF8)
if ($InstallText -notmatch ('(?m)^APP_VERSION="' + [regex]::Escape($AppVersion) + '"')) {
    throw "Version mismatch: install.sh APP_VERSION must match $AppVersion"
}

if ([string]::IsNullOrWhiteSpace($OutDir)) {
    $OutDir = Join-Path $RepoRoot "dist\retailinsight-deploy-$AppVersion"
}

Write-Host "Building linux/amd64 offline bundle for RetailInsight-Agent APP_VERSION=$AppVersion -> $OutDir"

if (Test-Path -LiteralPath $OutDir) {
    Remove-Item -Recurse -Force -LiteralPath $OutDir
}
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $OutDir "deploy\nginx") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $OutDir "config") | Out-Null

Push-Location $RepoRoot
try {
    $env:DOCKER_DEFAULT_PLATFORM = "linux/amd64"
    # Provide dummy build-time placeholders for compose required vars (not baked into image layers)
    $prevPw = $env:POSTGRES_PASSWORD
    $prevVault = $env:VAULT_MASTER_KEY
    $prevJwt = $env:JWT_SECRET_KEY
    $prevSalt = $env:PII_HASH_SALT
    try {
        if ([string]::IsNullOrWhiteSpace($env:POSTGRES_PASSWORD)) { $env:POSTGRES_PASSWORD = "build_placeholder_only" }
        if ([string]::IsNullOrWhiteSpace($env:VAULT_MASTER_KEY)) { $env:VAULT_MASTER_KEY = "0000000000000000000000000000000000000000000000000000000000000000" }
        if ([string]::IsNullOrWhiteSpace($env:JWT_SECRET_KEY)) { $env:JWT_SECRET_KEY = "build_placeholder_jwt_secret_key_32b" }
        if ([string]::IsNullOrWhiteSpace($env:PII_HASH_SALT)) { $env:PII_HASH_SALT = "build_placeholder_pii_salt" }

        docker compose -f docker-compose.yml build
        if ($LASTEXITCODE -ne 0) { throw "docker compose build failed" }
    } finally {
        if ($null -eq $prevPw) { Remove-Item Env:POSTGRES_PASSWORD -ErrorAction SilentlyContinue } else { $env:POSTGRES_PASSWORD = $prevPw }
        if ($null -eq $prevVault) { Remove-Item Env:VAULT_MASTER_KEY -ErrorAction SilentlyContinue } else { $env:VAULT_MASTER_KEY = $prevVault }
        if ($null -eq $prevJwt) { Remove-Item Env:JWT_SECRET_KEY -ErrorAction SilentlyContinue } else { $env:JWT_SECRET_KEY = $prevJwt }
        if ($null -eq $prevSalt) { Remove-Item Env:PII_HASH_SALT -ErrorAction SilentlyContinue } else { $env:PII_HASH_SALT = $prevSalt }
    }

    docker pull --platform linux/amd64 postgres:16.8-alpine
    if ($LASTEXITCODE -ne 0) { throw "docker pull postgres:16.8-alpine failed" }

    docker save -o (Join-Path $OutDir "retailinsight-app.tar") "retailinsight-app:$AppVersion"
    if ($LASTEXITCODE -ne 0) { throw "docker save retailinsight-app.tar failed" }

    docker save -o (Join-Path $OutDir "retailinsight-infra.tar") "retailinsight-nginx:$AppVersion" postgres:16.8-alpine
    if ($LASTEXITCODE -ne 0) { throw "docker save retailinsight-infra.tar failed" }

    Copy-Item "docker-compose.yml" (Join-Path $OutDir "docker-compose.yml") -Force
    Copy-Item "deploy\nginx\nginx.conf" (Join-Path $OutDir "deploy\nginx\nginx.conf") -Force
    Copy-Item "deploy\.env.docker.example" (Join-Path $OutDir "deploy\.env.docker.example") -Force
    Copy-Item "install.sh" (Join-Path $OutDir "install.sh") -Force
    Copy-Item "deploy\ctl.sh" (Join-Path $OutDir "ctl.sh") -Force
    Copy-Item "config\models.yaml" (Join-Path $OutDir "config\models.yaml") -Force

    Push-Location $OutDir
    try {
        $Targets = @(
            "retailinsight-app.tar",
            "retailinsight-infra.tar",
            "docker-compose.yml",
            "deploy/nginx/nginx.conf",
            "deploy/.env.docker.example",
            "install.sh",
            "ctl.sh",
            "config/models.yaml"
        )
        $Lines = foreach ($Rel in $Targets) {
            $Hash = (Get-FileHash -Algorithm SHA256 -Path $Rel).Hash.ToLowerInvariant()
            "$Hash  $Rel"
        }
        [System.IO.File]::WriteAllText(
            (Join-Path $OutDir "SHA256SUMS"),
            ($Lines -join "`n") + "`n",
            (New-Object System.Text.UTF8Encoding($false))
        )
    } finally {
        Pop-Location
    }
} finally {
    Pop-Location
}

Write-Host "Offline bundle directory created at: $OutDir"

if (-not $SkipArchive) {
    $ResolvedOut = (Resolve-Path $OutDir).Path
    $ArchiveParent = Split-Path -Parent $ResolvedOut
    $ArchiveName = "retailinsight-deploy-$AppVersion"
    $ArchivePath = Join-Path $ArchiveParent "$ArchiveName.tar.gz"
    if ((Split-Path -Leaf $ResolvedOut) -eq $ArchiveName) {
        tar -czf $ArchivePath -C $ArchiveParent $ArchiveName
        if ($LASTEXITCODE -ne 0) { throw "tar archive creation failed" }
    } else {
        $StageDir = Join-Path ([System.IO.Path]::GetTempPath()) ("retailinsight-stage-" + [System.Guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Force -Path $StageDir | Out-Null
        try {
            Copy-Item -Recurse -Force $ResolvedOut (Join-Path $StageDir $ArchiveName)
            tar -czf $ArchivePath -C $StageDir $ArchiveName
            if ($LASTEXITCODE -ne 0) { throw "tar archive creation failed" }
        } finally {
            Remove-Item -Recurse -Force $StageDir -ErrorAction SilentlyContinue
        }
    }
    $ArchiveSha = (Get-FileHash -Algorithm SHA256 -Path $ArchivePath).Hash.ToLowerInvariant()
    $ShaFile = "$ArchivePath.sha256"
    [System.IO.File]::WriteAllText(
        $ShaFile,
        "$ArchiveSha  $ArchiveName.tar.gz`n",
        (New-Object System.Text.UTF8Encoding($false))
    )
    Write-Host "Offline archive created at: $ArchivePath"
    Write-Host "Archive SHA-256: $ArchiveSha ($ShaFile)"
}
