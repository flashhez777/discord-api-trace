#Requires -Version 5.1
$ErrorActionPreference = "Stop"
$Owner = "flashhez777"
$Repo = "discord-api-trace"
$Releases = "https://github.com/$Owner/$Repo/releases"
$InstallDir = Join-Path $env:USERPROFILE "discord-api-trace"
$ArchiveName = "discord-api-trace.zip"
$Tag = $env:DISCORD_API_TRACE_TAG

function Write-Step([string]$Text) { Write-Host "  $Text" -ForegroundColor Yellow }
function Write-Ok([string]$Text) { Write-Host "  $Text" -ForegroundColor Green }
function Write-Bad([string]$Text) { Write-Host "  $Text" -ForegroundColor Red }

function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = @($machine, $user) -join ";"
}

function Find-Python {
    $candidates = @(
        @{ Exe = "py"; Args = @("-3") },
        @{ Exe = "python"; Args = @() },
        @{ Exe = "python3"; Args = @() }
    )
    foreach ($candidate in $candidates) {
        if (-not (Get-Command $candidate.Exe -ErrorAction SilentlyContinue)) { continue }
        try {
            $invokeArgs = @($candidate.Args) + @("-c", "import sys; print('%d.%d.%d' % sys.version_info[:3]); sys.exit(sys.version_info < (3, 11))")
            $version = & $candidate.Exe @invokeArgs 2>$null
            if ($LASTEXITCODE -eq 0) {
                return @{ Exe = $candidate.Exe; Args = @($candidate.Args); Version = ($version | Select-Object -Last 1) }
            }
        } catch { }
    }
    return $null
}

function Find-Node {
    if (-not (Get-Command node -ErrorAction SilentlyContinue) -or -not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) { return $null }
    try {
        $version = & node -p "process.versions.node" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $major = [int](($version -split '\.')[0])
        if ($major -ge 20) { return @{ Version = $version; Major = $major } }
    } catch { }
    return $null
}

function Ensure-Prerequisites {
    Refresh-Path
    $node = Find-Node
    if (-not $node) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "Node.js 20+ and npm are required. Install the Node.js LTS release from https://nodejs.org/ and rerun this installer."
        }
        Write-Step "Installing Node.js LTS with winget ..."
        winget install --exact --id OpenJS.NodeJS.LTS --silent --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) { throw "winget could not install Node.js. Install it from https://nodejs.org/ and rerun this installer." }
        Refresh-Path
        $node = Find-Node
    }
    if (-not $node) { throw "Node.js 20+ with npm was not found after installation. Restart PowerShell and rerun this installer." }
    Write-Ok "Node.js $($node.Version) and npm found"

    $python = Find-Python
    if (-not $python) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "Python 3.11+ is required. Install it from https://www.python.org/downloads/ and rerun this installer."
        }
        Write-Step "Installing Python 3.12 with winget ..."
        winget install --exact --id Python.Python.3.12 --silent --accept-package-agreements --accept-source-agreements
        if ($LASTEXITCODE -ne 0) { throw "winget could not install Python. Install Python 3.11+ and rerun this installer." }
        Refresh-Path
        $python = Find-Python
    }
    if (-not $python) { throw "Python 3.11+ was not found after installation. Restart PowerShell and rerun this installer." }
    Write-Ok "Python $($python.Version) found"
    return $python
}

function Resolve-ReleaseTag {
    if ($Tag) {
        if ($Tag -notmatch '^[A-Za-z0-9._-]+$') { throw "Invalid DISCORD_API_TRACE_TAG '$Tag'." }
        return $Tag
    }
    try {
        $headers = @{ "User-Agent" = "discord-api-trace-installer"; "Accept" = "application/vnd.github+json" }
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$Owner/$Repo/releases/latest" -Headers $headers -Method Get
        if (-not $release.tag_name) { throw "GitHub did not return a release tag." }
        return [string]$release.tag_name
    } catch {
        throw "Could not resolve a published release from $Releases. The release workflow must publish a release first. Details: $($_.Exception.GetBaseException().Message)"
    }
}

function Install-DiscordApiTrace {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = "SilentlyContinue"
    $tagName = Resolve-ReleaseTag
    $python = Ensure-Prerequisites
    $assetBase = "$Releases/download/$tagName"
    $tempRoot = Join-Path ([IO.Path]::GetTempPath()) ("discord-api-trace-" + [Guid]::NewGuid().ToString("N"))
    $archivePath = Join-Path $tempRoot $ArchiveName
    $sumsPath = Join-Path $tempRoot "SHA256SUMS"
    $extractPath = Join-Path $tempRoot "extract"

    Write-Host ""
    Write-Host "  Discord API Trace installer" -ForegroundColor Cyan
    Write-Host "  Release: $tagName" -ForegroundColor DarkGray
    Write-Host "  Install: $InstallDir" -ForegroundColor DarkGray
    Write-Host ""

    try {
        New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
        Write-Step "Downloading SHA256SUMS ..."
        Invoke-WebRequest -UseBasicParsing -Uri "$assetBase/SHA256SUMS" -OutFile $sumsPath
        $sumLine = Get-Content -Path $sumsPath | Where-Object { $_ -match ('^([0-9a-fA-F]{64})\s+\*?' + [regex]::Escape($ArchiveName) + '\s*$') } | Select-Object -First 1
        if (-not $sumLine -or $sumLine -notmatch '^([0-9a-fA-F]{64})\s+') { throw "The release SHA256SUMS file does not contain a valid checksum for $ArchiveName." }
        $expectedHash = $Matches[1].ToLowerInvariant()

        Write-Step "Downloading release archive ..."
        Invoke-WebRequest -UseBasicParsing -Uri "$assetBase/$ArchiveName" -OutFile $archivePath
        $actualHash = (Get-FileHash -Algorithm SHA256 -Path $archivePath).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) { throw "SHA-256 verification failed. Expected $expectedHash, received $actualHash. Nothing was installed." }
        Write-Ok "SHA-256 verified ($($actualHash.Substring(0, 16))...)"

        Write-Step "Extracting release to a temporary directory ..."
        Expand-Archive -LiteralPath $archivePath -DestinationPath $extractPath -Force
        $sourceRoot = Get-ChildItem -LiteralPath $extractPath -Directory -Force | Select-Object -First 1
        if (-not $sourceRoot -or -not (Test-Path -LiteralPath (Join-Path $sourceRoot.FullName "pyproject.toml") -PathType Leaf)) {
            throw "The release archive does not have the expected project structure (pyproject.toml is missing)."
        }

        New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
        foreach ($item in Get-ChildItem -LiteralPath $sourceRoot.FullName -Force) {
            if ($item.Name -in @(".git", ".venv", "node_modules", "data")) { continue }
            Copy-Item -LiteralPath $item.FullName -Destination $InstallDir -Recurse -Force
        }

        $projectFile = Join-Path $InstallDir "pyproject.toml"
        if (-not (Test-Path -LiteralPath $projectFile -PathType Leaf)) {
            throw "Project files were not copied correctly: $projectFile is missing."
        }

        Write-Step "Creating the Python virtual environment ..."
        $venvPath = Join-Path $InstallDir ".venv"
        $pythonArgs = @($python.Args) + @("-m", "venv", $venvPath)
        & $python.Exe @pythonArgs
        if ($LASTEXITCODE -ne 0) { throw "Python could not create the virtual environment." }
        $venvPython = Join-Path $venvPath "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw "The virtual environment Python executable was not created: $venvPython" }

        # pip resolves editable relative paths from the current working directory.
        # Always run pip and npm from the actual project root, not the caller's directory.
        Push-Location -LiteralPath $InstallDir
        try {
            if (-not (Test-Path -LiteralPath ".\pyproject.toml" -PathType Leaf)) {
                throw "The installer entered '$((Get-Location).Path)', but pyproject.toml is missing there."
            }

            Write-Step "Installing Python runtime and test dependencies ..."
            & $venvPython -m pip install --disable-pip-version-check --upgrade pip
            if ($LASTEXITCODE -ne 0) { throw "Could not upgrade pip in the project virtual environment." }

            & $venvPython -m pip install --disable-pip-version-check -e ".[dev]"
            if ($LASTEXITCODE -ne 0) {
                throw "Could not install Python dependencies from '$InstallDir'. Check that pyproject.toml exists and that pip can reach the package index."
            }

            Write-Step "Verifying the Python package ..."
            & $venvPython -m discord_api_trace --version
            if ($LASTEXITCODE -ne 0) { throw "The Python package installed but its CLI verification failed." }

            Write-Step "Installing Node.js project tooling with npm ..."
            & npm.cmd install --no-audit --no-fund
            if ($LASTEXITCODE -ne 0) { throw "npm could not install the Node.js project tools." }
        } finally {
            Pop-Location
        }

        $launcher = Join-Path $InstallDir "discord-api-trace.cmd"
        @'
@echo off
setlocal
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m discord_api_trace %*
exit /b %ERRORLEVEL%
'@ | Set-Content -LiteralPath $launcher -Encoding ASCII

        $currentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
        $pathEntries = @($currentUserPath -split ';' | Where-Object { $_ })
        if (-not ($pathEntries | Where-Object { $_.TrimEnd('\') -ieq $InstallDir.TrimEnd('\') })) {
            $newUserPath = (@($pathEntries) + $InstallDir) -join ';'
            [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
        }
        if (($env:Path -split ';' | Where-Object { $_.TrimEnd('\') -ieq $InstallDir.TrimEnd('\') }).Count -eq 0) {
            $env:Path = "$InstallDir;$env:Path"
        }

        Write-Ok "Installed to $InstallDir"
        Write-Ok "Python environment and npm tools are ready"
        Write-Host ""
        Write-Host "  Open a new PowerShell window, then run:" -ForegroundColor Cyan
        Write-Host "    discord-api-trace scan" -ForegroundColor White
        Write-Host "    discord-api-trace watch --interval 900" -ForegroundColor White
        Write-Host "    discord-api-trace history" -ForegroundColor White
        Write-Host ""
        Write-Host "  State: $env:LOCALAPPDATA\discord-api-trace\state.json" -ForegroundColor DarkGray
    } finally {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}

try {
    Install-DiscordApiTrace
} catch {
    Write-Bad $_.Exception.Message
    throw
}
