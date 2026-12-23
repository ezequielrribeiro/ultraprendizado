# ultraprendizado installer/updater for Windows (PowerShell 5.1+).
#
# Fresh install (GitHub release):
#   irm https://github.com/ezequielrribeiro/ultraprendizado/releases/latest/download/install.ps1 | iex
#
# Local bundle:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -From .\dist
#
# Update (also invoked by `ultraprendizado update`):
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Update -From <bundle-dir>

[CmdletBinding()]
param(
    [switch]$Update,
    [string]$From = "",
    [string]$Version = "",
    [switch]$Embeddings,
    [switch]$DryRun,
    [string]$StatusFile = ""
)

$ErrorActionPreference = "Stop"
$Repo = "ezequielrribeiro/ultraprendizado"
$LatestManifest = "https://github.com/$Repo/releases/latest/download/release.json"
$StateDir = if ($env:ULTRAPRENDIZADO_HOME) { $env:ULTRAPRENDIZADO_HOME } elseif ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA "ultraprendizado" } else { Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "ultraprendizado" }
$UpdatesDir = Join-Path $StateDir "updates"
$StatusFile = if ($StatusFile) { $StatusFile } else { Join-Path $UpdatesDir "last-status.json" }
$PythonPin = "3.12"

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Invoke-Checked {
    param([string[]]$Command, [string]$What)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $Command[0] @($Command[1..($Command.Count - 1)]) 2>&1 | ForEach-Object { Write-Host "    $_" }
        $exit = $LASTEXITCODE
        if ($null -eq $exit) { $exit = 0 }
    }
    finally {
        $ErrorActionPreference = $previous
    }
    if ($exit -ne 0) {
        throw "$What failed (exit $exit)"
    }
}

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user"
}

function Add-ToUserPath([string]$Directory) {
    if (-not $Directory) { return }
    $current = [Environment]::GetEnvironmentVariable("Path", "User")
    $parts = @($current -split ";" | Where-Object { $_ })
    if ($parts -notcontains $Directory) {
        $next = (@($parts) + $Directory) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $next, "User")
    }
    if (($env:Path -split ";") -notcontains $Directory) {
        $env:Path = "$Directory;$env:Path"
    }
}

function Ensure-Uv {
    $existing = Get-Command uv -ErrorAction SilentlyContinue
    if ($existing -and $existing.Source -notmatch '\\\.venv\\') {
        Write-Host "    uv: $($existing.Source)"
        return
    }
    if ($existing) {
        Write-Warning "uv found only in the checkout ($($existing.Source)); installing a persistent copy"
    }
    Write-Step "Installing uv"
    $installed = $false
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        try {
            Invoke-Checked @("winget", "install", "--id", "astral-sh.uv", "-e", "--silent", "--accept-package-agreements", "--accept-source-agreements") "winget install uv"
            $installed = $true
        }
        catch {
            Write-Warning "winget failed: $($_.Exception.Message)"
        }
    }
    if (-not $installed) {
        Invoke-Checked @("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "irm https://astral.sh/uv/install.ps1 | iex") "uv installer"
    }
    Refresh-Path
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw "uv was installed but is not on PATH. Open a new terminal and run this installer again."
    }
}

function Ensure-Python {
    Write-Step "Provisioning Python $PythonPin"
    Invoke-Checked @("uv", "python", "install", $PythonPin) "uv python install"
}

function Read-Manifest([string]$PathOrUrl) {
    if ($PathOrUrl -match "^https?://") {
        if ($PathOrUrl -notmatch "^https://") {
            throw "manifest URL must use HTTPS: $PathOrUrl"
        }
        [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
        return Invoke-RestMethod -Uri $PathOrUrl -UseBasicParsing
    }
    $path = $PathOrUrl
    if (Test-Path -LiteralPath $path -PathType Container) {
        $path = Join-Path $path "release.json"
    }
    if (-not (Test-Path -LiteralPath $path)) {
        throw "manifest not found: $path"
    }
    return Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
}

function Get-ManifestBase([string]$PathOrUrl) {
    if ($PathOrUrl -match "^https?://") {
        return $PathOrUrl.Substring(0, $PathOrUrl.LastIndexOf("/"))
    }
    if (Test-Path -LiteralPath $PathOrUrl -PathType Container) {
        return (Resolve-Path $PathOrUrl).Path
    }
    return (Split-Path -Parent (Resolve-Path $PathOrUrl).Path)
}

function Resolve-ManifestSource {
    if ($From) { return $From }
    return $LatestManifest
}

function Get-Artifact {
    param([string]$Name, [string]$Base, [string]$Dest)
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Dest) | Out-Null
    if ($Base -match "^https?://") {
        if ($Base -notmatch "^https://") { throw "artifact base URL must use HTTPS: $Base" }
        $url = "$Base/$Name"
        Invoke-WebRequest -Uri $url -OutFile $Dest -UseBasicParsing
    }
    else {
        $source = Join-Path $Base $Name
        if (-not (Test-Path -LiteralPath $source)) { throw "artifact not found: $source" }
        $sourceFull = [IO.Path]::GetFullPath($source)
        $destFull = [IO.Path]::GetFullPath($Dest)
        if ($sourceFull -ne $destFull) {
            Copy-Item -LiteralPath $source -Destination $Dest -Force
        }
    }
    return $Dest
}

function Assert-Hash([string]$Path, [string]$Expected) {
    if (-not $Expected) { throw "manifest has no sha256 for $Path" }
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLower()
    if ($actual -ne $Expected.ToLower()) {
        throw "SHA256 mismatch for $Path`: $actual"
    }
}

function Get-ToolBin {
    try {
        $bin = (& uv tool dir --bin 2>$null | Select-Object -First 1)
        if ($bin) { return $bin.Trim() }
    }
    catch { }
    return (Join-Path $env:USERPROFILE ".local\bin")
}

function Get-CliPath {
    $candidate = Join-Path (Get-ToolBin) "ultraprendizado.exe"
    if (Test-Path -LiteralPath $candidate) { return $candidate }
    return "ultraprendizado"
}

function Install-Core {
    param($Manifest, [string]$Base, [string]$WorkDir)
    Write-Step "Installing ultraprendizado $($Manifest.version)"
    $core = $Manifest.core
    if (-not $core -or -not $core.wheel -or -not $core.sha256) {
        throw "invalid manifest: missing core wheel/sha256"
    }
    New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
    $wheel = Get-Artifact -Name ([string]$core.wheel) -Base $Base -Dest (Join-Path $WorkDir ([string]$core.wheel))
    Assert-Hash $wheel ([string]$core.sha256)
    if ($Manifest.installer) {
        $installer = Get-Artifact -Name ([string]$Manifest.installer) -Base $Base -Dest (Join-Path $WorkDir ([string]$Manifest.installer))
        if ($Manifest.installer_sha256) {
            Assert-Hash $installer ([string]$Manifest.installer_sha256)
        }
        elseif ($Base -match "^https?://") {
            throw "manifest has no installer_sha256"
        }
    }
    $manifestPath = Join-Path $WorkDir "release.json"
    $Manifest | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $manifestPath -Encoding UTF8

    $uvArgs = @("tool", "install", "--python", $PythonPin, "--force")
    $uvArgs += $wheel
    if ($Embeddings) {
        $uvArgs += @("--with", "sentence-transformers")
    }
    $attempt = 0
    while ($true) {
        try {
            Invoke-Checked (@("uv") + $uvArgs) "uv tool install"
            break
        }
        catch {
            $attempt++
            if ($attempt -ge 3) {
                throw "uv tool install failed. Close any running ultraprendizado server and try again. $($_.Exception.Message)"
            }
            Write-Warning "uv tool install failed (file in use?); retrying ($attempt/3)"
            Start-Sleep -Seconds 1
        }
    }
    $bin = Get-ToolBin
    Add-ToUserPath $bin
    if (-not (Get-Command ultraprendizado -ErrorAction SilentlyContinue)) {
        $env:Path = "$bin;$env:Path"
    }
}

function Initialize-Config {
    Write-Step "Preparing config"
    $env:ULTRAPRENDIZADO_ENV_FILE = Join-Path $StateDir ".env"
    Invoke-Checked @((Get-CliPath), "init") "ultraprendizado init"
}

function Test-Installation {
    Write-Step "Running doctor"
    Invoke-Checked @((Get-CliPath), "doctor") "ultraprendizado doctor"
}

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
$statusVersion = ""
$statusExit = 0
$statusError = ""

try {
    Write-Step "ultraprendizado installer"
    Write-Host "    state: $StateDir"

    $source = Resolve-ManifestSource
    $manifest = Read-Manifest $source
    $statusVersion = [string]$manifest.version
    if (-not $statusVersion) { throw "manifest has no 'version'" }
    if ($Version -and $Version -ne $statusVersion) {
        throw "manifest version $statusVersion does not match -Version $Version"
    }
    if ($manifest.python) {
        $manifestPython = [string]$manifest.python
        if ($manifestPython -notmatch '^\d+\.\d+(\.\d+)?$') {
            throw "manifest python must look like 3.12: $manifestPython"
        }
        $PythonPin = $manifestPython
    }
    $base = Get-ManifestBase $source
    if ($DryRun) {
        Write-Host "dry-run: would install $statusVersion from $base into $StateDir"
        return
    }

    Ensure-Uv
    Ensure-Python

    $work = if ($Update -and $From -and (Test-Path -LiteralPath $From -PathType Container)) {
        (Resolve-Path $From).Path
    } else {
        Join-Path $UpdatesDir $statusVersion
    }
    if (-not (Test-Path -LiteralPath (Join-Path $work "release.json"))) {
        New-Item -ItemType Directory -Force -Path $work | Out-Null
        $manifest | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Join-Path $work "release.json") -Encoding UTF8
    }
    Install-Core -Manifest $manifest -Base $base -WorkDir $work
    Initialize-Config
    Test-Installation

    Write-Step "Done"
    $bin = Get-ToolBin
    Write-Host "    ultraprendizado: $(Join-Path $bin 'ultraprendizado.exe')"
    Write-Host "    Open a new terminal if the command is not found."
    Write-Host "    Start with: ultraprendizado start --open"
    Write-Host "    Update later with: ultraprendizado update"
}
catch {
    $statusExit = 1
    $statusError = $_.Exception.Message
    Write-Host ""
    Write-Host "ERRO: $statusError" -ForegroundColor Red
}
finally {
    if (-not $DryRun) {
        try {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $StatusFile) | Out-Null
            [ordered]@{
                version  = $statusVersion
                exit     = $statusExit
                finished = ($statusExit -eq 0)
                error    = $statusError
                at       = (Get-Date).ToString("o")
            } | ConvertTo-Json -Depth 3 | Set-Content -LiteralPath $StatusFile -Encoding UTF8
        }
        catch { }
    }
}

if ($statusExit -ne 0) { exit $statusExit }
