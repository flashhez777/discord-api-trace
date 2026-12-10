#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:USERPROFILE "discord-api-trace"),
    [string]$Version = $env:DISCORD_API_TRACE_TAG,
    [string]$LogPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Owner = "flashhez777"
$Repo = "discord-api-trace"
$Releases = "https://github.com/$Owner/$Repo/releases"
$ArchiveName = "discord-api-trace.zip"
$script:InstallDir = [IO.Path]::GetFullPath($InstallDir)
if ([string]::IsNullOrWhiteSpace($LogPath)) {
    $logRoot = if ($env:LOCALAPPDATA) {
        Join-Path $env:LOCALAPPDATA "$Repo\logs"
    } else {
        Join-Path $env:USERPROFILE "AppData\Local\$Repo\logs"
    }
    $LogPath = Join-Path $logRoot ("installer-{0}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"))
}
$script:LogPath = [IO.Path]::GetFullPath($LogPath)
$script:TempRoot = $null

function Write-Log {
    param(
        [ValidateSet("DEBUG", "INFO", "WARN", "ERROR")]
        [string]$Level,
        [Parameter(Mandatory = $true)]
        [string]$Message
    )
    $line = "{0} [{1}] {2}" -f ([DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ")), $Level, $Message
    try {
        $directory = Split-Path -Parent $script:LogPath
        if ($directory) {
            New-Item -ItemType Directory -Force -Path $directory -ErrorAction Stop | Out-Null
        }
        Add-Content -LiteralPath $script:LogPath -Value $line -Encoding UTF8 -ErrorAction Stop
    } catch {
        Write-Warning "Could not write installer log '$script:LogPath': $($_.Exception.Message)"
    }
}

function Write-Step([string]$Text) {
    Write-Host "  $Text" -ForegroundColor Yellow
    Write-Log -Level INFO -Message $Text
}

function Write-Ok([string]$Text) {
    Write-Host "  $Text" -ForegroundColor Green
    Write-Log -Level INFO -Message $Text
}

function Write-Bad([string]$Text) {
    Write-Host "  $Text" -ForegroundColor Red
    Write-Log -Level ERROR -Message $Text
}

function Invoke-LoggedCommand {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$ArgumentList,
        [Parameter(Mandatory = $true)][string]$FailureMessage
    )
    Write-Log -Level DEBUG -Message ("Executing: {0} {1}" -f $FilePath, ($ArgumentList -join " "))
    & $FilePath @ArgumentList 2>&1 | ForEach-Object {
        $line = [string]$_
        Write-Host $line
        Write-Log -Level INFO -Message $line
    }
    $exitCode = $LASTEXITCODE
    if ($exitCode -ne 0) {
        throw "$FailureMessage (exit code $exitCode). See installer log: $script:LogPath"
    }
}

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
        if (-not (Get-Command $candidate.Exe -ErrorAction SilentlyContinue)) {
            continue
        }
        try {
            $invokeArgs = @($candidate.Args) + @(
                "-c",
                "import sys; print('%d.%d.%d' % sys.version_info[:3]); sys.exit(sys.version_info < (3, 11))"
            )
            $versionOutput = & $candidate.Exe @invokeArgs 2>&1
            $exitCode = $LASTEXITCODE
            if ($exitCode -eq 0) {
                $version = [string]($versionOutput | Select-Object -Last 1)
                return @{
                    Exe = $candidate.Exe
                    Args = @($candidate.Args)
                    Version = $version
                }
            }
            Write-Log -Level DEBUG -Message ("Rejected Python candidate {0}: {1}" -f $candidate.Exe, ($versionOutput -join " "))
        } catch {
            Write-Log -Level DEBUG -Message ("Python candidate {0} failed: {1}" -f $candidate.Exe, $_.Exception.Message)
        }
    }
    return $null
}

function Ensure-Python {
    Refresh-Path
    $python = Find-Python
    if (-not $python) {
        if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
            throw "Python 3.11+ is required. Install it from https://www.python.org/downloads/ and rerun this installer."
        }
        Write-Step "Installing Python 3.12 with winget ..."
        Invoke-LoggedCommand -FilePath "winget" -ArgumentList @(
            "install", "--exact", "--id", "Python.Python.3.12", "--silent",
            "--accept-package-agreements", "--accept-source-agreements"
        ) -FailureMessage "winget could not install Python. Install Python 3.11+ and rerun this installer"
        Refresh-Path
        $python = Find-Python
    }
    if (-not $python) {
        throw "Python 3.11+ was not found after installation. Restart PowerShell and rerun this installer."
    }
    Write-Ok "Python $($python.Version) found"
    return $python
}

function Resolve-ReleaseTag {
    if (-not [string]::IsNullOrWhiteSpace($Version)) {
        if ($Version -notmatch '^[A-Za-z0-9._-]+$') {
            throw "Invalid release version '$Version'."
        }
        return $Version
    }
    try {
        $headers = @{
            "User-Agent" = "discord-api-trace-installer"
            "Accept" = "application/vnd.github+json"
        }
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$Owner/$Repo/releases/latest" -Headers $headers -Method Get
        if (-not $release.tag_name) {
            throw "GitHub did not return a release tag."
        }
        return [string]$release.tag_name
    } catch {
        throw "Could not resolve a published release from $Releases. The release workflow must publish a release first. Details: $($_.Exception.GetBaseException().Message)"
    }
}

function Install-DiscordApiTrace {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = "SilentlyContinue"
    $tagName = Resolve-ReleaseTag
    $python = Ensure-Python
    $assetBase = "$Releases/download/$tagName"
    $script:TempRoot = Join-Path ([IO.Path]::GetTempPath()) ("discord-api-trace-" + [Guid]::NewGuid().ToString("N"))
    $archivePath = Join-Path $script:TempRoot $ArchiveName
    $sumsPath = Join-Path $script:TempRoot "SHA256SUMS"
    $extractPath = Join-Path $script:TempRoot "extract"

    Write-Host ""
    Write-Host "  Discord API Trace installer" -ForegroundColor Cyan
    Write-Host "  Release: $tagName" -ForegroundColor DarkGray
    Write-Host "  Install: $script:InstallDir" -ForegroundColor DarkGray
    Write-Host "  Log: $script:LogPath" -ForegroundColor DarkGray
    Write-Host ""

    try {
        New-Item -ItemType Directory -Force -Path $script:TempRoot | Out-Null

        Write-Step "Downloading release SHA-256 manifest ..."
        Invoke-WebRequest -UseBasicParsing -Uri "$assetBase/SHA256SUMS" -OutFile $sumsPath
        $sumLine = Get-Content -LiteralPath $sumsPath |
            Where-Object { $_ -match ('^([0-9a-fA-F]{64})\s+\*?' + [regex]::Escape($ArchiveName) + '\s*$') } |
            Select-Object -First 1
        if (-not $sumLine -or $sumLine -notmatch '^([0-9a-fA-F]{64})\s+') {
            throw "The release SHA256SUMS file does not contain a valid checksum for $ArchiveName."
        }
        $expectedHash = $Matches[1].ToLowerInvariant()

        Write-Step "Downloading release archive ..."
        Invoke-WebRequest -UseBasicParsing -Uri "$assetBase/$ArchiveName" -OutFile $archivePath
        $actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "SHA-256 verification failed. Expected $expectedHash, received $actualHash. Nothing was installed."
        }
        Write-Ok "SHA-256 verified ($($actualHash.Substring(0, 16))...)"

        Write-Step "Extracting release to a temporary directory ..."
        Expand-Archive -LiteralPath $archivePath -DestinationPath $extractPath -Force
        $sourceRoot = Join-Path $extractPath "discord-api-trace"
        if (-not (Test-Path -LiteralPath (Join-Path $sourceRoot "pyproject.toml") -PathType Leaf)) {
            throw "The release archive does not have the expected project structure (pyproject.toml is missing)."
        }

        New-Item -ItemType Directory -Force -Path $script:InstallDir | Out-Null
        foreach ($item in Get-ChildItem -LiteralPath $sourceRoot -Force) {
            if ($item.Name -in @(".git", ".venv", "node_modules", "data", "__pycache__")) {
                continue
            }
            Copy-Item -LiteralPath $item.FullName -Destination $script:InstallDir -Recurse -Force
        }

        $projectFile = Join-Path $script:InstallDir "pyproject.toml"
        if (-not (Test-Path -LiteralPath $projectFile -PathType Leaf)) {
            throw "Project files were not copied correctly: $projectFile is missing."
        }

        Write-Step "Creating the Python virtual environment ..."
        $venvPath = Join-Path $script:InstallDir ".venv"
        $pythonArgs = @($python.Args) + @("-m", "venv", $venvPath)
        Invoke-LoggedCommand -FilePath $python.Exe -ArgumentList $pythonArgs -FailureMessage "Python could not create the virtual environment"
        $venvPython = Join-Path $venvPath "Scripts\python.exe"
        if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
            throw "The virtual environment Python executable was not created: $venvPython"
        }

        # pip resolves editable relative paths from the current working directory.
        # Always run pip from the installed project root, not the caller's directory.
        Push-Location -LiteralPath $script:InstallDir
        try {
            if (-not (Test-Path -LiteralPath ".\pyproject.toml" -PathType Leaf)) {
                throw "The installer entered '$((Get-Location).Path)', but pyproject.toml is missing there."
            }

            Write-Step "Installing the Python monitor ..."
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @(
                "-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip"
            ) -FailureMessage "Could not upgrade pip in the project virtual environment"

            $installArguments = @(
                "-m", "pip", "install", "--disable-pip-version-check", "-e", "."
            )
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList $installArguments -FailureMessage "Could not install the Python monitor from $script:InstallDir"

            Write-Step "Verifying the monitor CLI ..."
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @(
                "-m", "discord_api_trace", "--version"
            ) -FailureMessage "The Python package installed but its CLI verification failed"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @(
                "-c", "import discord_api_trace, httpx, rich; print('Python runtime dependencies verified.')"
            ) -FailureMessage "The monitor runtime dependencies could not be imported"
        } finally {
            Pop-Location
        }

        $launcher = Join-Path $script:InstallDir "discord-api-trace.cmd"
        @'
@echo off
setlocal
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m discord_api_trace %*
exit /b %ERRORLEVEL%
'@ | Set-Content -LiteralPath $launcher -Encoding ASCII

        $currentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
        $pathEntries = @($currentUserPath -split ';' | Where-Object { $_ })
        $pathExists = $false
        foreach ($entry in $pathEntries) {
            if ($entry.TrimEnd('\') -ieq $script:InstallDir.TrimEnd('\')) {
                $pathExists = $true
                break
            }
        }
        if (-not $pathExists) {
            $newUserPath = (@($pathEntries) + $script:InstallDir) -join ';'
            [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
        }

        $sessionPathExists = $false
        foreach ($entry in ($env:Path -split ';')) {
            if ($entry.TrimEnd('\') -ieq $script:InstallDir.TrimEnd('\')) {
                $sessionPathExists = $true
                break
            }
        }
        if (-not $sessionPathExists) {
            $env:Path = "$script:InstallDir;$env:Path"
        }

        Write-Ok "Installed to $script:InstallDir"
        Write-Ok "Python virtual environment and monitor CLI are ready"
        Write-Host ""
        Write-Host "  Open a new PowerShell window, then run:" -ForegroundColor Cyan
        Write-Host "    discord-api-trace scan" -ForegroundColor White
        Write-Host "    discord-api-trace watch --interval 900" -ForegroundColor White
        Write-Host "    discord-api-trace status" -ForegroundColor White
        Write-Host "    discord-api-trace history" -ForegroundColor White
        Write-Host ""
        Write-Host "  State: $env:LOCALAPPDATA\discord-api-trace\state.json" -ForegroundColor DarkGray
        Write-Host "  Log:   $script:LogPath" -ForegroundColor DarkGray
        Write-Log -Level INFO -Message "Installation completed successfully"
    } finally {
        if ($script:TempRoot -and (Test-Path -LiteralPath $script:TempRoot)) {
            Remove-Item -LiteralPath $script:TempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

try {
    Write-Log -Level INFO -Message "Installer started"
    Write-Log -Level INFO -Message "Install directory: $script:InstallDir"
    Install-DiscordApiTrace
} catch {
    Write-Bad $_.Exception.GetBaseException().Message
    Write-Log -Level ERROR -Message ("Installation failed: " + $_.Exception.ToString())
    throw
}
