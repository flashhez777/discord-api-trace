#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:USERPROFILE "discord-api-trace"),
    [string]$Version = $env:DISCORD_API_TRACE_TAG,
    [string]$LogPath,
    [switch]$SelfTest,
    [switch]$NoLaunch,
    [switch]$NoPause
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$script:Owner = "flashhez777"
$script:Repo = "discord-api-trace"
$script:Releases = "https://github.com/$($script:Owner)/$($script:Repo)/releases"
$script:ArchiveName = "discord-api-trace.zip"
$script:InstallDir = [IO.Path]::GetFullPath($InstallDir)
$script:VenvPath = $null
$script:TempRoot = $null
$script:LogReady = $false

if ([string]::IsNullOrWhiteSpace($LogPath)) {
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $logRoot = Join-Path $env:LOCALAPPDATA "$($script:Repo)\logs"
    } else {
        $logRoot = Join-Path $env:USERPROFILE "AppData\Local\$($script:Repo)\logs"
    }
    $LogPath = Join-Path $logRoot ("installer-{0}.log" -f (Get-Date -Format "yyyyMMdd-HHmmss"))
}
$script:LogPath = [IO.Path]::GetFullPath($LogPath)

function Write-Log {
    param(
        [ValidateSet("DEBUG", "INFO", "WARN", "ERROR")]
        [string]$Level,
        [Parameter(Mandatory = $true)]
        [AllowNull()]
        [AllowEmptyString()]
        [object]$Message
    )

    if ($null -eq $Message) {
        $Message = "<null message>"
    } elseif (($Message -is [string]) -and $Message.Length -eq 0) {
        # Native processes may emit blank output lines. Keep them visible in
        # the log without allowing parameter binding to abort installation.
        $Message = "<empty message>"
    } else {
        $Message = [string]$Message
    }

    $line = "{0} [{1}] {2}" -f ([DateTime]::UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ")), $Level, $Message
    try {
        if (-not $script:LogReady) {
            $directory = Split-Path -Parent $script:LogPath
            if ($directory) {
                New-Item -ItemType Directory -Force -Path $directory -ErrorAction Stop | Out-Null
            }
            $script:LogReady = $true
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

function Wait-OnInstallerFailure {
    # Keep Explorer's short-lived PowerShell console open after a failure.
    # Automation can pass -NoPause to retain normal non-interactive behavior.
    if ($NoPause) { return }
    try {
        $interactiveConsole = ($Host.Name -eq 'ConsoleHost' -and [Environment]::UserInteractive -and -not [Console]::IsInputRedirected)
        if ($interactiveConsole) {
            Write-Host ''
            Write-Host 'The installation failed. This window will stay open so you can read the error.' -ForegroundColor Red
            Write-Host ('Installer log: ' + $script:LogPath) -ForegroundColor Yellow
            [void](Read-Host 'Press Enter to close this window')
        }
    } catch {
        Write-Log -Level WARN -Message ('Could not wait for console acknowledgement: ' + $_.Exception.GetBaseException().Message)
    }
}

function Invoke-NativeProcess {
    <#
      Execute a native process without allowing PowerShell's optional native
      stderr preference to convert a normal non-zero exit into a premature
      terminating error. Always collect the real exit code and both streams.
    #>
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$ArgumentList,
        [Parameter(Mandatory = $true)]
        [string]$FailureMessage,
        [switch]$AllowFailure,
        [switch]$ShowOutput
    )

    Write-Log -Level DEBUG -Message ("Executing: {0} {1}" -f $FilePath, ($ArgumentList -join " "))

    # PowerShell 7.3+ can optionally turn native stderr/non-zero exits into
    # PowerShell errors. Disable that preference locally; this function owns
    # native exit-code handling on both Windows PowerShell 5.1 and pwsh.
    $nativePreference = Get-Variable -Name "PSNativeCommandUseErrorActionPreference" -ErrorAction SilentlyContinue
    if ($null -ne $nativePreference) {
        Set-Variable -Name "PSNativeCommandUseErrorActionPreference" -Scope Local -Value $false
    }

    $output = @()
    $exitCode = 127
    try {
        $output = @(& $FilePath @ArgumentList 2>&1)
        if ($null -ne $LASTEXITCODE) {
            $exitCode = [int]$LASTEXITCODE
        }
    } catch {
        $detail = $_.Exception.GetBaseException().Message
        Write-Log -Level ERROR -Message ("Could not start '{0}': {1}" -f $FilePath, $detail)
        if ($AllowFailure) {
            return [pscustomobject]@{
                ExitCode = 127
                Output = @($detail)
            }
        }
        throw "$FailureMessage. Could not start '$FilePath': $detail. See installer log: $script:LogPath"
    }

    foreach ($item in $output) {
        $line = [string]$item
        if ($ShowOutput) {
            Write-Host $line
        }
        Write-Log -Level INFO -Message $line
    }

    if ($exitCode -ne 0 -and -not $AllowFailure) {
        $outputLines = @($output | ForEach-Object { [string]$_ })
        $outputTail = @($outputLines | Select-Object -Last 12) -join [Environment]::NewLine
        if ([string]::IsNullOrWhiteSpace($outputTail)) { $outputTail = '<the process returned no diagnostic output>' }
        Write-Log -Level ERROR -Message (('{0} (exit code {1}). Output tail: {2}' -f $FailureMessage, $exitCode, $outputTail))
        throw "$FailureMessage (exit code $exitCode). Last output:`n$outputTail`nSee installer log: $script:LogPath"
    }

    return [pscustomobject]@{
        ExitCode = $exitCode
        Output = @($output)
    }
}

function Invoke-LoggedCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$ArgumentList,
        [Parameter(Mandatory = $true)]
        [string]$FailureMessage
    )

    $null = Invoke-NativeProcess -FilePath $FilePath -ArgumentList $ArgumentList -FailureMessage $FailureMessage -ShowOutput
}

function Refresh-Path {
    # Merge the persisted machine/user paths with the current process path.
    # Keeping the process value matters for portable tools and paths injected
    # by a package manager or the PowerShell host that launched this installer.
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $processPath = $env:Path
    $seen = @{}
    $entries = New-Object 'System.Collections.Generic.List[string]'

    foreach ($value in @($machinePath, $userPath, $processPath)) {
        foreach ($entry in ([string]$value -split ';')) {
            $candidate = $entry.Trim().Trim('"')
            if ([string]::IsNullOrWhiteSpace($candidate)) {
                continue
            }
            $key = $candidate.TrimEnd('\')
            if (-not $seen.ContainsKey($key)) {
                $seen[$key] = $true
                $entries.Add($candidate)
            }
        }
    }

    $env:Path = $entries -join ";"
}

function Test-PythonVenvSupport {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @(),
        [string]$ProbeParent
    )
    $probeRoot = if ([string]::IsNullOrWhiteSpace($ProbeParent)) {
        [IO.Path]::GetTempPath()
    } else {
        [IO.Path]::GetFullPath($ProbeParent)
    }
    if (-not (Test-Path -LiteralPath $probeRoot -PathType Container)) {
        try {
            New-Item -ItemType Directory -Force -Path $probeRoot -ErrorAction Stop | Out-Null
        } catch {
            Write-Log -Level WARN -Message ("Could not create Python venv probe directory '{0}': {1}" -f $probeRoot, $_.Exception.GetBaseException().Message)
            return $false
        }
    }
    $probePath = Join-Path $probeRoot ('.discord-api-trace-python-probe-' + [Guid]::NewGuid().ToString('N'))
    $probePython = Join-Path $probePath 'Scripts\python.exe'
    $probePythonw = Join-Path $probePath 'Scripts\pythonw.exe'
    $result = $null
    $check = $null
    try {
        $arguments = @($ArgumentList) + @('-m', 'venv', $probePath)
        $result = Invoke-NativeProcess -FilePath $FilePath -ArgumentList $arguments -FailureMessage 'Python virtual-environment smoke test failed' -AllowFailure
        if ($result.ExitCode -eq 0 -and (Test-Path -LiteralPath $probePython -PathType Leaf) -and (Test-Path -LiteralPath $probePythonw -PathType Leaf)) {
            $check = Invoke-NativeProcess -FilePath $probePython -ArgumentList @('-m', 'pip', '--version') -FailureMessage 'Python virtual-environment pip bootstrap test failed' -AllowFailure
            if ($check.ExitCode -eq 0) { return $true }
        }
        $details = @($result.Output | ForEach-Object { [string]$_ })
        if ($null -ne $check) { $details += @($check.Output | ForEach-Object { [string]$_ }) }
        $detailText = @($details | Select-Object -Last 10) -join ' | '
        Write-Log -Level WARN -Message ("Rejected Python runtime '{0}' because it could not create a working Windows venv under '{1}'. Output: {2}" -f $FilePath, $probeRoot, $detailText)
        return $false
    } catch {
        Write-Log -Level WARN -Message ("Python venv smoke test failed for '{0}' under '{1}': {2}" -f $FilePath, $probeRoot, $_.Exception.GetBaseException().Message)
        return $false
    } finally {
        if (Test-Path -LiteralPath $probePath) {
            Remove-Item -LiteralPath $probePath -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
function Resolve-PythonRuntime {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [string[]]$ArgumentList = @()
    )

    $runtimeCode = "import os, sys, venv, ensurepip; print('PYTHON_EXE=' + os.path.realpath(sys.executable)); print('PYTHON_VERSION=%d.%d.%d' % sys.version_info[:3]); sys.exit(0 if sys.version_info >= (3, 11) and os.path.isfile(os.path.join(sys.base_prefix, 'pythonw.exe')) else 1)"
    $previousConfirm = $env:PYTHON_MANAGER_CONFIRM
    $previousAutomaticInstall = $env:PYTHON_MANAGER_AUTOMATIC_INSTALL
    try {
        if ($ArgumentList.Count -gt 0 -and $ArgumentList[0] -eq "exec") {
            $env:PYTHON_MANAGER_CONFIRM = "false"
            $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = "true"
        }
        $probe = Invoke-NativeProcess -FilePath $FilePath -ArgumentList (@($ArgumentList) + @("-c", $runtimeCode)) -FailureMessage "Python runtime resolution failed" -AllowFailure
    } finally {
        if ($null -eq $previousConfirm) {
            Remove-Item Env:\PYTHON_MANAGER_CONFIRM -ErrorAction SilentlyContinue
        } else {
            $env:PYTHON_MANAGER_CONFIRM = $previousConfirm
        }
        if ($null -eq $previousAutomaticInstall) {
            Remove-Item Env:\PYTHON_MANAGER_AUTOMATIC_INSTALL -ErrorAction SilentlyContinue
        } else {
            $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = $previousAutomaticInstall
        }
    }

    if ($probe.ExitCode -ne 0) {
        Write-Log -Level DEBUG -Message ("Rejected Python candidate {0} {1}: {2}" -f $FilePath, (@($ArgumentList) -join ' '), (($probe.Output | ForEach-Object { [string]$_ }) -join " "))
        return $null
    }

    $probeLines = @($probe.Output | ForEach-Object { [string]$_ })
    $executableLine = [string]($probeLines | Where-Object { $_ -match '^PYTHON_EXE=' } | Select-Object -Last 1)
    $versionLine = [string]($probeLines | Where-Object { $_ -match '^PYTHON_VERSION=' } | Select-Object -Last 1)
    $versionMatch = [regex]::Match($versionLine, '^PYTHON_VERSION=(\d+\.\d+\.\d+)$')
    if (-not $versionMatch.Success) {
        Write-Log -Level WARN -Message ("Python candidate '{0}' did not report a parseable interpreter version." -f $FilePath)
        return $null
    }

    $selectedExe = $FilePath
    $selectedArgs = @($ArgumentList)
    if ($executableLine -match '^PYTHON_EXE=(.+)$') {
        $reportedExe = $Matches[1].Trim()
        if (Test-Path -LiteralPath $reportedExe -PathType Leaf) {
            # Pin the actual interpreter; do not route venv creation through py.exe.
            $selectedExe = [IO.Path]::GetFullPath($reportedExe)
            $selectedArgs = @()
            Write-Log -Level INFO -Message ("Resolved Python launcher '{0}' to interpreter '{1}'." -f $FilePath, $selectedExe)
        } else {
            Write-Log -Level WARN -Message ("Python launcher '{0}' reported an unavailable sys.executable '{1}'; retaining its launcher arguments." -f $FilePath, $reportedExe)
        }
    }

    return @{
        Exe = $selectedExe
        Args = @($selectedArgs)
        Version = $versionMatch.Groups[1].Value
    }
}

function Find-Python {
    param(
        [switch]$SupportedOnly,
        [string[]]$ExcludeVersion = @()
    )

    $candidates = @(
        @{ Exe = "pymanager"; Args = @("exec", "-V:3.15") },
        @{ Exe = "py"; Args = @("exec", "-V:3.15") },
        @{ Exe = "py"; Args = @("-V:3.15") },
        @{ Exe = "py"; Args = @("-3.15") },
        @{ Exe = "python3.15"; Args = @() },
        @{ Exe = "pymanager"; Args = @("exec", "-V:3.14") },
        @{ Exe = "py"; Args = @("exec", "-V:3.14") },
        @{ Exe = "py"; Args = @("-V:3.14") },
        @{ Exe = "py"; Args = @("-3.14") },
        @{ Exe = "python3.14"; Args = @() },
        @{ Exe = "py"; Args = @("-V:3.12") },
        @{ Exe = "py"; Args = @("-3.12") },
        @{ Exe = "python3.12"; Args = @() },
        @{ Exe = "py"; Args = @("-V:3.11") },
        @{ Exe = "py"; Args = @("-3.11") },
        @{ Exe = "python3.11"; Args = @() }
    )

    if (-not $SupportedOnly) {
        $candidates += @(
            @{ Exe = "py"; Args = @("-3") },
            @{ Exe = "python"; Args = @() },
            @{ Exe = "python3"; Args = @() }
        )
    }

    foreach ($candidate in $candidates) {
        $application = Get-Command $candidate.Exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -eq $application) { continue }

        $runtime = Resolve-PythonRuntime -FilePath $application.Source -ArgumentList @($candidate.Args)
        if ($null -eq $runtime) { continue }

        $versionParts = @(([string]$runtime.Version) -split '\.')
        $versionKey = if ($versionParts.Count -ge 2) { "$($versionParts[0]).$($versionParts[1])" } else { [string]$runtime.Version }
        if ($ExcludeVersion -contains $versionKey) {
            Write-Log -Level DEBUG -Message ("Skipping Python {0} because recovery excludes that runtime." -f $runtime.Version)
            continue
        }

        Write-Log -Level INFO -Message ("Selected Python {0} using the actual interpreter executable '{1}'." -f $runtime.Version, $runtime.Exe)
        return $runtime
    }

    return $null
}
function Add-PythonManagerPaths {
    # The manager exposes command aliases in WindowsApps and interpreter
    # aliases in LocalAppData\Python\bin.
    $candidatePaths = @()
    if (-not [string]::IsNullOrWhiteSpace($env:LOCALAPPDATA)) {
        $candidatePaths += (Join-Path $env:LOCALAPPDATA "Microsoft\WindowsApps")
        $candidatePaths += (Join-Path $env:LOCALAPPDATA "Python\bin")
    }

    $existing = @([string]$env:Path -split ';' | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
    foreach ($candidate in $candidatePaths) {
        $alreadyPresent = @($existing | Where-Object {
            $_.Trim().Trim('"').TrimEnd('\') -ieq $candidate.TrimEnd('\')
        }).Count -gt 0
        if ((Test-Path -LiteralPath $candidate -PathType Container) -and -not $alreadyPresent) {
            $env:Path = "$candidate;$env:Path"
            $existing += $candidate
        }
    }
}

function Get-PythonInstallManagerCommand {
    Add-PythonManagerPaths
    foreach ($commandName in @("pymanager", "py")) {
        $application = Get-Command $commandName -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -eq $application) { continue }

        $help = Invoke-NativeProcess -FilePath $application.Source -ArgumentList @("help", "install") -FailureMessage "Python install-manager capability check failed" -AllowFailure
        if ($help.ExitCode -eq 0) {
            Write-Log -Level INFO -Message ("Python install manager found at '{0}'." -f $application.Source)
            return $application
        }
    }
    return $null
}

function Install-PythonManager {
    $manager = Get-PythonInstallManagerCommand
    if ($null -ne $manager) { return $manager }

    $winget = Get-Command "winget" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -ne $winget) {
        Write-Step "Installing the official Python install manager with WinGet ..."
        $wingetResult = Invoke-NativeProcess -FilePath $winget.Source -ArgumentList @(
            "install", "9NQ7512CXL7T", "--exact", "--silent",
            "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"
        ) -FailureMessage "WinGet could not install the official Python install manager" -AllowFailure -ShowOutput

        Refresh-Path
        Add-PythonManagerPaths
        $manager = Get-PythonInstallManagerCommand
        if ($null -ne $manager) { return $manager }
        Write-Log -Level WARN -Message ("WinGet Python manager installation returned exit code {0}, but its commands were not found." -f $wingetResult.ExitCode)
    }

    # The signed python.org AppInstaller feed is the supported PowerShell
    # fallback when the Microsoft Store / WinGet route is unavailable.
    Write-Step "Trying the official Python.org Python install manager AppInstaller ..."
    try {
        Add-AppxPackage -AppInstallerFile "https://www.python.org/ftp/python/pymanager/pymanager.appinstaller" -ErrorAction Stop
        Refresh-Path
        Add-PythonManagerPaths
        $manager = Get-PythonInstallManagerCommand
        if ($null -ne $manager) {
            Write-Ok "Official Python install manager installed and verified"
            return $manager
        }
        Write-Log -Level WARN -Message "Python.org AppInstaller completed, but manager commands were not found on PATH."
    } catch {
        Write-Log -Level WARN -Message ("Python.org AppInstaller installation failed: {0}" -f $_.Exception.GetBaseException().Message)
    }

    return $null
}
function Ensure-Python {
    Refresh-Path
    Add-PythonManagerPaths
    $python = Find-Python

    if (-not $python) {
        Write-Step "No usable Python runtime was found; installing the official Python install manager and a managed Python 3.15 runtime ..."
        if (Install-PythonRuntime -PythonVersion "3.15") {
            Refresh-Path
            Add-PythonManagerPaths
            $python = Find-Python
        }
    }

    if (-not $python) {
        throw "No usable Python 3.11+ runtime was found. The installer attempted to bootstrap the official Python install manager using WinGet and the signed python.org AppInstaller, then provision Python 3.15. If both package sources are blocked, install the standard Python 3.12 distribution from https://www.python.org/downloads/. Venv creation is tested on the actual installation filesystem. See installer log: $script:LogPath"
    }

    Write-Ok "Python $($python.Version) found"
    Write-Log -Level INFO -Message ("Python executable: {0}" -f $python.Exe)
    Write-Log -Level INFO -Message ("Python launcher arguments: {0}" -f (@($python.Args) -join ' '))
    return $python
}
function Install-PythonRuntime {
    param([string]$PythonVersion = "3.15")

    $manager = Install-PythonManager
    if ($null -ne $manager) {
        Write-Step ("Downloading and installing a clean standard Python {0} runtime ..." -f $PythonVersion)
        $previousConfirm = $env:PYTHON_MANAGER_CONFIRM
        $previousAutomaticInstall = $env:PYTHON_MANAGER_AUTOMATIC_INSTALL
        try {
            $env:PYTHON_MANAGER_CONFIRM = "false"
            $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = "true"
            # --force ignores cached packages and replaces a damaged managed runtime.
            $install = Invoke-NativeProcess -FilePath $manager.Source -ArgumentList @(
                "install", "--force", $PythonVersion
            ) -FailureMessage ("Python install manager could not provision Python {0}" -f $PythonVersion) -AllowFailure -ShowOutput
        } finally {
            if ($null -eq $previousConfirm) {
                Remove-Item Env:\PYTHON_MANAGER_CONFIRM -ErrorAction SilentlyContinue
            } else {
                $env:PYTHON_MANAGER_CONFIRM = $previousConfirm
            }
            if ($null -eq $previousAutomaticInstall) {
                Remove-Item Env:\PYTHON_MANAGER_AUTOMATIC_INSTALL -ErrorAction SilentlyContinue
            } else {
                $env:PYTHON_MANAGER_AUTOMATIC_INSTALL = $previousAutomaticInstall
            }
        }

        if ($install.ExitCode -eq 0) {
            Refresh-Path
            Add-PythonManagerPaths
            return $true
        }

        Write-Log -Level WARN -Message ("Python install manager failed to provision Python {0} (exit {1})." -f $PythonVersion, $install.ExitCode)
    }

    # Keep the direct CPython 3.12 WinGet route as a fallback where MSIX
    # deployment is unavailable but the standard Python package is available.
    if ($PythonVersion -eq "3.12") {
        $winget = Get-Command "winget" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $winget) {
            Write-Step "Trying the standalone Python 3.12 package through WinGet ..."
            $legacyInstall = Invoke-NativeProcess -FilePath $winget.Source -ArgumentList @(
                "install", "--exact", "--id", "Python.Python.3.12", "--silent",
                "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"
            ) -FailureMessage "WinGet could not install standard Python 3.12" -AllowFailure -ShowOutput
            if ($legacyInstall.ExitCode -eq 0) {
                Refresh-Path
                return $true
            }
            Write-Log -Level WARN -Message ("WinGet standard Python 3.12 install failed (exit {0})." -f $legacyInstall.ExitCode)
        }
    }

    Write-Log -Level WARN -Message ("No available installer could provision a clean Python {0} runtime." -f $PythonVersion)
    return $false
}
function Get-PythonVenvPath {
    param([string]$LocalDataPath = $env:LOCALAPPDATA)

    if ([string]::IsNullOrWhiteSpace($LocalDataPath)) {
        if ([string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
            throw "Windows did not provide LOCALAPPDATA or USERPROFILE; a persistent Python runtime location cannot be selected."
        }
        $LocalDataPath = Join-Path $env:USERPROFILE "AppData\Local"
    }

    $localDataRoot = [IO.Path]::GetFullPath($LocalDataPath)
    $programsRoot = Join-Path $localDataRoot "Programs"
    $runtimeRoot = Join-Path $programsRoot $script:Repo
    if (Test-Path -LiteralPath $runtimeRoot) {
        $runtimeItem = Get-Item -LiteralPath $runtimeRoot -Force
        if (-not $runtimeItem.PSIsContainer) {
            throw "The dedicated runtime path exists but is not a directory: $runtimeRoot"
        }
        if (($runtimeItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to place the Python runtime inside a reparse-point directory: $runtimeRoot"
        }
    }

    return [IO.Path]::GetFullPath((Join-Path $runtimeRoot ".venv"))
}

function New-PythonVirtualEnvironment {
    param(
        [Parameter(Mandatory = $true)][hashtable]$Python,
        [Parameter(Mandatory = $true)][string]$Path
    )

    $fullVenvPath = [IO.Path]::GetFullPath($Path)
    $expectedPython = Join-Path $fullVenvPath 'Scripts\python.exe'
    $expectedPythonw = Join-Path $fullVenvPath 'Scripts\pythonw.exe'
    $parent = Split-Path -Parent $fullVenvPath
    if (-not (Test-Path -LiteralPath $parent -PathType Container)) {
        New-Item -ItemType Directory -Force -Path $parent -ErrorAction Stop | Out-Null
    }

    $filesystemProbePath = Join-Path $parent (".discord-api-trace-write-probe-" + [Guid]::NewGuid().ToString("N"))
    try {
        [IO.File]::WriteAllText($filesystemProbePath, "write-test", [Text.Encoding]::ASCII)
    } catch {
        throw "The dedicated Python runtime directory is not writable: '$parent'. Details: $($_.Exception.GetBaseException().Message). Choose a writable LOCALAPPDATA location or correct its permissions. See installer log: $script:LogPath"
    } finally {
        Remove-Item -LiteralPath $filesystemProbePath -Force -ErrorAction SilentlyContinue
    }

    $pythonCandidates = New-Object 'System.Collections.Generic.List[object]'
    $pythonCandidates.Add($Python)
    $lastFailure = $null
    $excludedVersions = New-Object 'System.Collections.Generic.List[string]'
    $runtimeProvisionAttempts = New-Object 'System.Collections.Generic.List[string]'

    while ($pythonCandidates.Count -gt 0) {
        $candidate = $pythonCandidates[0]
        $pythonCandidates.RemoveAt(0)
        Write-Step ("Checking Python {0} against the dedicated runtime filesystem ..." -f $candidate.Version)

        $runtimeArgs = @($candidate.Args) + @('-c', "import sys, venv, ensurepip; print('Interpreter:', sys.executable); print('Version:', sys.version.replace(chr(10), ' ')); print('Base prefix:', sys.base_prefix)")
        $runtimeCheck = Invoke-NativeProcess -FilePath $candidate.Exe -ArgumentList $runtimeArgs -FailureMessage 'The selected Python runtime cannot import venv and ensurepip' -AllowFailure -ShowOutput
        if ($runtimeCheck.ExitCode -ne 0) {
            $lastFailure = "Python $($candidate.Version) cannot import venv/ensurepip."
        } elseif (-not (Test-PythonVenvSupport -FilePath $candidate.Exe -ArgumentList @($candidate.Args) -ProbeParent $parent)) {
            $lastFailure = "Python $($candidate.Version) cannot create python.exe, pythonw.exe and pip in the dedicated runtime directory."
        } else {
            if (Test-Path -LiteralPath $fullVenvPath) {
                $existingVenv = Get-Item -LiteralPath $fullVenvPath -Force
                if (($existingVenv.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                    throw "Refusing to replace a virtual-environment path that is a reparse point: $fullVenvPath"
                }
                if (-not $existingVenv.PSIsContainer) {
                    throw "The virtual-environment path exists but is not a directory: $fullVenvPath"
                }
                Write-Step "Removing incomplete virtual environment from the previous installation ..."
                Remove-Item -LiteralPath $fullVenvPath -Recurse -Force -ErrorAction Stop
                if (Test-Path -LiteralPath $fullVenvPath) {
                    throw "Could not remove the previous virtual environment at '$fullVenvPath'. Close any process using it and retry."
                }
            }

            Write-Step "Creating the isolated Python environment at $fullVenvPath ..."
            $venvArguments = @($candidate.Args) + @('-m', 'venv', $fullVenvPath)
            $createResult = Invoke-NativeProcess -FilePath $candidate.Exe -ArgumentList $venvArguments -FailureMessage "Python failed while creating the virtual environment at '$fullVenvPath'" -AllowFailure -ShowOutput

            $createdVenv = ($createResult.ExitCode -eq 0) -and (Test-Path -LiteralPath $expectedPython -PathType Leaf) -and (Test-Path -LiteralPath $expectedPythonw -PathType Leaf)
            if ($createdVenv) {
                $verifyCode = "import sys; print('Virtual environment:', sys.executable); print('Prefix:', sys.prefix); assert sys.prefix != sys.base_prefix, 'Python did not enter the virtual environment'"
                $verify = Invoke-NativeProcess -FilePath $expectedPython -ArgumentList @('-c', $verifyCode) -FailureMessage 'The new virtual-environment Python failed its startup check' -AllowFailure -ShowOutput
                $pipCheck = Invoke-NativeProcess -FilePath $expectedPython -ArgumentList @('-m', 'pip', '--version') -FailureMessage 'The new virtual-environment pip bootstrap check failed' -AllowFailure -ShowOutput
                if ($verify.ExitCode -eq 0 -and $pipCheck.ExitCode -eq 0) {
                    Write-Ok ("Python {0} virtual environment created and verified." -f $candidate.Version)
                    return $expectedPython
                }
                $lastFailure = "Python $($candidate.Version) created the venv files, but interpreter startup or pip bootstrap failed."
            } else {
                $outputTail = @($createResult.Output | ForEach-Object { [string]$_ } | Select-Object -Last 12) -join ' | '
                $lastFailure = "Python $($candidate.Version) failed to create the venv files (exit $($createResult.ExitCode)). $outputTail"
            }

            if (Test-Path -LiteralPath $fullVenvPath) {
                Write-Log -Level WARN -Message "Removing incomplete virtual environment after failed creation attempt."
                try {
                    Remove-Item -LiteralPath $fullVenvPath -Recurse -Force -ErrorAction Stop
                } catch {
                    Write-Log -Level WARN -Message ("Could not completely remove the partial venv: {0}" -f $_.Exception.GetBaseException().Message)
                }
            }
        }

        Write-Log -Level WARN -Message $lastFailure
        $versionParts = @(([string]$candidate.Version) -split '\.')
        $excludeVersion = if ($versionParts.Count -ge 2) { "$($versionParts[0]).$($versionParts[1])" } else { "" }
        if (-not [string]::IsNullOrWhiteSpace($excludeVersion) -and -not $excludedVersions.Contains($excludeVersion)) {
            $excludedVersions.Add($excludeVersion)
        }

        $fallback = Find-Python -SupportedOnly -ExcludeVersion $excludedVersions.ToArray()
        if ($null -eq $fallback) {
            $provisionVersions = @($excludeVersion, "3.15", "3.14", "3.12", "3.11")
            foreach ($fallbackVersion in $provisionVersions) {
                $isCleanReplacement = (
                    $fallbackVersion -eq $excludeVersion -and
                    -not $runtimeProvisionAttempts.Contains($fallbackVersion)
                )
                if ([string]::IsNullOrWhiteSpace($fallbackVersion) -or
                    ($excludedVersions.Contains($fallbackVersion) -and -not $isCleanReplacement) -or
                    $runtimeProvisionAttempts.Contains($fallbackVersion)) {
                    continue
                }

                $runtimeProvisionAttempts.Add($fallbackVersion)
                Write-Step ("Provisioning clean Python {0} through the official install manager ..." -f $fallbackVersion)
                if (Install-PythonRuntime -PythonVersion $fallbackVersion) {
                    $manager = Get-PythonInstallManagerCommand
                    if ($null -ne $manager) {
                        $resolvedFallback = Resolve-PythonRuntime -FilePath $manager.Source -ArgumentList @("exec", "-V:$fallbackVersion")
                        if ($null -ne $resolvedFallback -and $resolvedFallback.Version -like "$fallbackVersion.*") {
                            $fallback = $resolvedFallback
                            break
                        }
                        Write-Log -Level WARN -Message ("The Python manager did not resolve the requested clean Python {0} runtime." -f $fallbackVersion)
                    }
                    Refresh-Path
                    Add-PythonManagerPaths
                    $fallback = Find-Python -SupportedOnly -ExcludeVersion $excludedVersions.ToArray()
                    if ($null -ne $fallback) { break }
                }
            }
        }

        if ($null -ne $fallback) {
            Write-Log -Level INFO -Message ("Retrying venv creation with Python {0} from {1}." -f $fallback.Version, $fallback.Exe)
            $pythonCandidates.Add($fallback)
        } else {
            Write-Log -Level WARN -Message "No untried installed or provisionable Python 3.11+ runtime remains for venv recovery."
        }
    }

    throw "Could not create a working venv in the dedicated runtime directory '$parent'. $lastFailure Selected Python runtime: $($Python.Exe) ($($Python.Version)). The installer now keeps Python environments outside the project folder. Check antivirus/Controlled Folder Access and permissions for this runtime directory. See installer log: $script:LogPath"
}
function Resolve-ReleaseTag {
    param(
        [string]$RequestedVersion = $Version
    )

    if (-not [string]::IsNullOrWhiteSpace($RequestedVersion)) {
        if ($RequestedVersion -notmatch '^v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$') {
            throw "Invalid release version '$RequestedVersion'. Use a semantic version such as 0.1.1 or v0.1.1."
        }
        return "v$($Matches[1])"
    }

    try {
        $headers = @{
            "User-Agent" = "discord-api-trace-installer"
            "Accept" = "application/vnd.github+json"
        }
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/$($script:Owner)/$($script:Repo)/releases/latest" -Headers $headers -Method Get -TimeoutSec 30 -ErrorAction Stop

        if ([string]$release.tag_name -notmatch '^v\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$') {
            throw "GitHub returned an invalid release tag '$($release.tag_name)'."
        }
        return [string]$release.tag_name
    } catch {
        throw "Could not resolve a published release from $($script:Releases). Details: $($_.Exception.GetBaseException().Message)"
    }
}

function Get-ExpectedHash {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ManifestPath,
        [Parameter(Mandatory = $true)]
        [string]$AssetName
    )

    $manifest = [IO.File]::ReadAllText($ManifestPath, [Text.Encoding]::UTF8)
    $manifest = $manifest.TrimStart([char]0xFEFF)
    $pattern = '(?im)^\s*([0-9a-f]{64})\s+\*?' + [regex]::Escape($AssetName) + '\s*$'
    $matches = [regex]::Matches($manifest, $pattern)

    if ($matches.Count -eq 0) {
        throw "The release SHA256SUMS file does not contain a valid checksum for '$AssetName'."
    }

    $hashes = @($matches | ForEach-Object { $_.Groups[1].Value.ToLowerInvariant() } | Select-Object -Unique)
    if ($hashes.Count -ne 1) {
        throw "The release SHA256SUMS file contains conflicting checksums for '$AssetName'."
    }

    return [string]$hashes[0]
}

function Test-SafeInstallDirectory {
    param([Parameter(Mandatory = $true)][string]$Path)
    $fullPath = [IO.Path]::GetFullPath($Path)
    $pathRoot = [IO.Path]::GetPathRoot($fullPath)
    $trimChars = [char[]]@([char]92, [char]47)
    if (($fullPath.TrimEnd($trimChars)) -ieq ($pathRoot.TrimEnd($trimChars))) {
        throw "Refusing to use a filesystem root as the install directory: $fullPath"
    }
    if (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        $profilePath = [IO.Path]::GetFullPath($env:USERPROFILE).TrimEnd($trimChars)
        if ($fullPath.TrimEnd($trimChars) -ieq $profilePath) {
            throw "Refusing to install directly into the current user's profile root: $fullPath"
        }
    }
    if ([IO.File]::Exists($fullPath)) { throw "The install path is a file, not a directory: $fullPath" }
    if (Test-Path -LiteralPath $fullPath) {
        $existing = Get-Item -LiteralPath $fullPath -Force
        if (-not $existing.PSIsContainer) { throw "The install path is not a directory: $fullPath" }
    }
    if (-not [string]::IsNullOrWhiteSpace($env:SystemRoot)) {
        $systemRoot = [IO.Path]::GetFullPath($env:SystemRoot).TrimEnd([char[]]@([char]92)) + [IO.Path]::DirectorySeparatorChar
        $candidate = $fullPath.TrimEnd([char[]]@([char]92)) + [IO.Path]::DirectorySeparatorChar
        if ($candidate.StartsWith($systemRoot, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to install inside the Windows system directory: $fullPath"
        }
    }
    return $fullPath
}

function Invoke-DownloadWithRetry {
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [Parameter(Mandatory = $true)][string]$OutFile,
        [Parameter(Mandatory = $true)][ValidateRange(1, 600)][int]$TimeoutSec,
        [ValidateRange(1, 6)][int]$Attempts = 3
    )
    for ($attempt = 1; $attempt -le $Attempts; $attempt++) {
        try {
            if (Test-Path -LiteralPath $OutFile) {
                Remove-Item -LiteralPath $OutFile -Force -ErrorAction Stop
            }
            Invoke-WebRequest -UseBasicParsing -Uri $Uri -OutFile $OutFile -TimeoutSec $TimeoutSec -ErrorAction Stop
            $downloadInfo = Get-Item -LiteralPath $OutFile -ErrorAction Stop
            if ($downloadInfo.Length -le 0) { throw "The download completed without producing a non-empty file." }
            Write-Log -Level INFO -Message ("Downloaded {0}" -f $Uri)
            return
        } catch {
            $detail = $_.Exception.GetBaseException().Message
            $statusCode = 0
            try {
                if ($null -ne $_.Exception.Response) { $statusCode = [int]$_.Exception.Response.StatusCode }
            } catch { }
            if (($statusCode -ge 400) -and ($statusCode -lt 500) -and ($statusCode -ne 429)) {
                throw "Download rejected by the server (HTTP $statusCode): $Uri. Details: $detail"
            }
            if ($attempt -ge $Attempts) {
                throw "Download failed after $Attempts attempts: $Uri. Check DNS, proxy and certificate trust. Details: $detail"
            }
            Write-Log -Level WARN -Message ("Download attempt {0}/{1} failed for {2}: {3}" -f $attempt, $Attempts, $Uri, $detail)
            Start-Sleep -Seconds ([Math]::Min(2 * $attempt, 6))
        }
    }
}

function Assert-ReleaseArchive {
    param([Parameter(Mandatory = $true)][string]$ArchivePath)
    Add-Type -AssemblyName System.IO.Compression -ErrorAction Stop
    Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction Stop
    $archive = [System.IO.Compression.ZipFile]::OpenRead($ArchivePath)
    try {
        $hasProjectFile = $false
        $seenEntries = @{}
        foreach ($entry in $archive.Entries) {
            $entryName = $entry.FullName.Replace('\', '/')
            $normalizedName = $entryName.TrimEnd('/')
            $segments = $normalizedName.Split('/')
            $isUnsafe = [IO.Path]::IsPathRooted($entryName)
            $isUnsafe = $isUnsafe -or ($entryName -match '^[A-Za-z]:')
            $isUnsafe = $isUnsafe -or $entryName.Contains(':')
            $isUnsafe = $isUnsafe -or ($segments.Count -eq 0)
            $isUnsafe = $isUnsafe -or ($segments[0] -ne 'discord-api-trace')
            $isUnsafe = $isUnsafe -or ($segments -contains '')
            $isUnsafe = $isUnsafe -or ($segments -contains '.')
            $isUnsafe = $isUnsafe -or ($segments -contains '..')
            if ($isUnsafe) {
                throw "The release archive contains an unsafe path: $($entry.FullName)"
            }

            # Windows filesystems are case-insensitive by default. Reject
            # duplicate paths that could overwrite one another on extraction.
            $entryKey = $normalizedName.ToLowerInvariant()
            if ($seenEntries.ContainsKey($entryKey)) {
                throw "The release archive contains a duplicate path: $($entry.FullName)"
            }
            $seenEntries[$entryKey] = $true

            $unixType = (($entry.ExternalAttributes -shr 16) -band 0xF000)
            if ($unixType -eq 0xA000) {
                throw "The release archive contains a symbolic link: $($entry.FullName)"
            }
            if (($unixType -ne 0) -and ($unixType -ne 0x8000) -and ($unixType -ne 0x4000)) {
                throw "The release archive contains an unsupported special file: $($entry.FullName)"
            }
            if ($entryName -eq "discord-api-trace/pyproject.toml") { $hasProjectFile = $true }
        }
        if (-not $hasProjectFile) {
            throw "The release archive does not contain discord-api-trace/pyproject.toml."
        }
    } finally { $archive.Dispose() }
}

function Stop-ExistingDashboardProcesses {
    # Stop both the legacy in-project venv and the new LocalAppData runtime.
    $scriptsDirectories = @((Join-Path $script:InstallDir ".venv\Scripts"))
    if (-not [string]::IsNullOrWhiteSpace($script:VenvPath)) {
        $scriptsDirectories += (Join-Path $script:VenvPath "Scripts")
    }
    $scriptsRoots = @(
        $scriptsDirectories |
            Where-Object { Test-Path -LiteralPath $_ -PathType Container } |
            ForEach-Object { [IO.Path]::GetFullPath($_).TrimEnd('\') + '\' }
    )
    if ($scriptsRoots.Count -eq 0) { return }

    $foundProcesses = @()
    try {
        $foundProcesses = @(
            Get-CimInstance -ClassName Win32_Process -Filter "Name = 'python.exe' OR Name = 'pythonw.exe'" -ErrorAction Stop |
                Where-Object {
                    $executable = [string]$_.ExecutablePath
                    if ([string]::IsNullOrWhiteSpace($executable)) { return $false }
                    try {
                        $fullExecutable = [IO.Path]::GetFullPath($executable)
                        $matchesRuntime = $false
                        foreach ($scriptsRoot in $scriptsRoots) {
                            if ($fullExecutable.StartsWith($scriptsRoot, [StringComparison]::OrdinalIgnoreCase)) {
                                $matchesRuntime = $true
                                break
                            }
                        }
                        $matchesRuntime
                    } catch { $false }
                }
        )
    } catch {
        Write-Log -Level WARN -Message ("Could not enumerate installed Python processes through WMI/CIM: {0}" -f $_.Exception.GetBaseException().Message)
        return
    }

    $processIds = @($foundProcesses | ForEach-Object { [int]$_.ProcessId })
    foreach ($process in $foundProcesses) {
        try {
            Write-Step ("Stopping existing Discord API Trace Python process {0} ..." -f $process.ProcessId)
            Stop-Process -Id ([int]$process.ProcessId) -Force -ErrorAction Stop
        } catch {
            if (Get-Process -Id ([int]$process.ProcessId) -ErrorAction SilentlyContinue) {
                throw "Could not stop Discord API Trace process $($process.ProcessId) using '$($process.ExecutablePath)'. Close the dashboard and retry. Details: $($_.Exception.GetBaseException().Message)"
            }
        }
    }

    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $remaining = @($processIds | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
        if ($remaining.Count -eq 0) {
            if ($processIds.Count -gt 0) { Write-Ok "Existing Discord API Trace processes stopped" }
            return
        }
        Start-Sleep -Milliseconds 250
    }
    throw "Discord API Trace still has a Python process using the installation virtual environment. Close it and retry."
}
function Test-DiscordApiTraceScheduledTaskIdentity {
    param(
        [AllowEmptyString()]
        [string]$TaskName,
        [object[]]$Actions = @()
    )

    # Match the product's task-name namespace, including the historical
    # "Discord API Trace Dashboard" name shown in older installations.
    if ($TaskName -match '(?i)^Discord API Trace(?:\s|$)') {
        return $true
    }

    # Also identify registrations by their action. This catches old task-name
    # variants while avoiding unrelated tasks that merely mention Discord.
    foreach ($action in $Actions) {
        $identityParts = @()
        foreach ($propertyName in @("Path", "Arguments", "WorkingDirectory")) {
            try {
                $value = $action.$propertyName
                if ($null -ne $value) {
                    $identityParts += [string]$value
                }
            } catch {
                # Non-executable Task Scheduler action types do not expose
                # every IExecAction property.
            }
        }

        $identity = $identityParts -join " "
        if ($identity -match '(?i)(?:discord_api_trace\.gui|discord-api-trace)') {
            return $true
        }
    }

    return $false
}

function Remove-DiscordApiTraceScheduledTasks {
    # Remove stale registrations from previous releases before doing network
    # work and re-check immediately before the post-install GUI launch.
    # This installer never creates, enables, or starts Scheduled Tasks.
    $scheduler = $null
    $folders = New-Object 'System.Collections.Generic.List[object]'
    $pendingFolders = New-Object 'System.Collections.Generic.Queue[object]'
    $removedCount = 0

    try {
        # The Task Scheduler COM API is available independently of whether
        # the optional PowerShell ScheduledTasks module is imported.
        $scheduler = New-Object -ComObject "Schedule.Service"
        $scheduler.Connect()
        $pendingFolders.Enqueue($scheduler.GetFolder("\"))

        while ($pendingFolders.Count -gt 0) {
            $folder = $pendingFolders.Dequeue()
            $folders.Add($folder)

            foreach ($childFolder in $folder.GetFolders(0)) {
                $pendingFolders.Enqueue($childFolder)
            }

            # Flag 1 includes hidden tasks so an old registration cannot hide
            # from installer cleanup.
            foreach ($registeredTask in $folder.GetTasks(1)) {
                $taskName = [string]$registeredTask.Name
                $actions = @($registeredTask.Definition.Actions)
                if (-not (Test-DiscordApiTraceScheduledTaskIdentity -TaskName $taskName -Actions $actions)) {
                    continue
                }

                $taskPath = [string]$registeredTask.Path
                Write-Step ("Removing Discord API Trace scheduled task: {0}" -f $taskPath)

                # TASK_STATE_RUNNING = 4. Stop task instances before deleting
                # the registration so it cannot remain active in this session.
                if ([int]$registeredTask.State -eq 4) {
                    $registeredTask.Stop(0)
                    $currentTask = $null
                    for ($attempt = 0; $attempt -lt 40; $attempt++) {
                        Start-Sleep -Milliseconds 250
                        try {
                            $currentTask = $folder.GetTask($taskName, 0)
                        } catch {
                            $currentTask = $null
                            break
                        }
                        if ([int]$currentTask.State -ne 4) {
                            break
                        }
                    }
                    if ($null -ne $currentTask -and [int]$currentTask.State -eq 4) {
                        throw ("Discord API Trace task is still running and could not be stopped: {0}" -f $taskPath)
                    }
                }

                $folder.DeleteTask($taskName, 0)
                $remainingTasks = @($folder.GetTasks(1) | Where-Object { [string]$_.Name -eq $taskName })
                if ($remainingTasks.Count -gt 0) {
                    throw ("Discord API Trace scheduled task still exists after deletion: {0}" -f $taskPath)
                }

                $removedCount++
                Write-Ok ("Removed scheduled task: {0}" -f $taskPath)
            }
        }

        # Final read-back across every folder proves that neither the known
        # task name nor a task action targeting this application remains.
        foreach ($folder in $folders) {
            foreach ($registeredTask in $folder.GetTasks(1)) {
                $taskName = [string]$registeredTask.Name
                $actions = @($registeredTask.Definition.Actions)
                if (Test-DiscordApiTraceScheduledTaskIdentity -TaskName $taskName -Actions $actions) {
                    throw ("Discord API Trace scheduled task remains registered: {0}" -f [string]$registeredTask.Path)
                }
            }
        }
    } catch {
        throw "Could not fully remove Discord API Trace Scheduled Tasks. Details: $($_.Exception.GetBaseException().Message)"
    }

    if ($removedCount -eq 0) {
        Write-Log -Level INFO -Message "No Discord API Trace Scheduled Tasks were registered."
    } else {
        Write-Ok ("Removed and verified {0} Discord API Trace scheduled task(s)." -f $removedCount)
    }
}

function Add-InstallDirectoryToPath {
    $installPath = $script:InstallDir.TrimEnd('\')
    $currentUserPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $pathEntries = @(
        [string]$currentUserPath -split ';' |
            ForEach-Object { $_.Trim().Trim('"') } |
            Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    )

    $pathExists = $false
    foreach ($entry in $pathEntries) {
        if ($entry.TrimEnd('\') -ieq $installPath) {
            $pathExists = $true
            break
        }
    }

    if (-not $pathExists) {
        try {
            $newUserPath = (@($pathEntries) + $script:InstallDir) -join ';'
            [Environment]::SetEnvironmentVariable("Path", $newUserPath, "User")
        } catch {
            Write-Log -Level WARN -Message ("Could not persist the install directory to the user PATH: " + $_.Exception.GetBaseException().Message)
            Write-Warning "The monitor is installed, but the user PATH could not be updated. Use '$($script:InstallDir)\discord-api-trace.cmd'."
        }
    }

    # Make the launcher available immediately in this PowerShell session even
    # when the persistent user PATH update was denied or exceeded system limits.
    $sessionPathExists = $false
    foreach ($entry in ([string]$env:Path -split ';')) {
        if ($entry.Trim().Trim('"').TrimEnd('\') -ieq $installPath) {
            $sessionPathExists = $true
            break
        }
    }
    if (-not $sessionPathExists) {
        $env:Path = "$($script:InstallDir);$env:Path"
    }
}

function Invoke-InstallerSelfTests {
    Write-Step "Running installer self-tests (no downloads or system changes) ..."

    $validVersion = Resolve-ReleaseTag -RequestedVersion "0.1.1"
    if ($validVersion -ne "v0.1.1") {
        throw "Self-test failed: version normalization."
    }

    $validPrefixedVersion = Resolve-ReleaseTag -RequestedVersion "v0.1.1"
    if ($validPrefixedVersion -ne "v0.1.1") {
        throw "Self-test failed: prefixed version normalization."
    }

    $invalidVersionRejected = $false
    try {
        $null = Resolve-ReleaseTag -RequestedVersion "../main"
    } catch {
        $invalidVersionRejected = $true
    }
    if (-not $invalidVersionRejected) {
        throw "Self-test failed: invalid release versions must be rejected."
    }

    $testRoot = Join-Path ([IO.Path]::GetTempPath()) ("discord-api-trace-installer-test-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $testRoot | Out-Null
    try {
        $legacyNamedTaskMatches = Test-DiscordApiTraceScheduledTaskIdentity -TaskName "Discord API Trace Dashboard"
        $legacyAction = [pscustomobject]@{
            Path = "C:\\Python\\pythonw.exe"
            Arguments = "-m discord_api_trace.gui"
            WorkingDirectory = "C:\\Users\\tester\\discord-api-trace"
        }
        $legacyActionTaskMatches = Test-DiscordApiTraceScheduledTaskIdentity -TaskName "Old Dashboard Job" -Actions @($legacyAction)
        $unrelatedAction = [pscustomobject]@{
            Path = "C:\\Windows\\System32\\UsoClient.exe"
            Arguments = "StartScan"
            WorkingDirectory = "C:\\Windows\\System32"
        }
        $unrelatedTaskMatches = Test-DiscordApiTraceScheduledTaskIdentity -TaskName "Windows Update" -Actions @($unrelatedAction)
        if (-not $legacyNamedTaskMatches -or -not $legacyActionTaskMatches -or $unrelatedTaskMatches) {
            throw "Self-test failed: Discord API Trace task identification must match app tasks and preserve unrelated tasks."
        }

        $originalLogPath = $script:LogPath
        $originalLogReady = $script:LogReady
        try {
            $script:LogPath = Join-Path $testRoot "empty-message-self-test.log"
            $script:LogReady = $false
            Write-Log -Level INFO -Message ""
            Write-Log -Level INFO -Message $null
            $loggerOutput = [IO.File]::ReadAllText($script:LogPath)
            if ($loggerOutput -notmatch '\[INFO\] <empty message>' -or $loggerOutput -notmatch '\[INFO\] <null message>') {
                throw "Self-test failed: empty message self-test did not preserve empty and null log entries."
            }
        } finally {
            $script:LogPath = $originalLogPath
            $script:LogReady = $originalLogReady
        }

        $manifestPath = Join-Path $testRoot "SHA256SUMS"
        $expectedHash = "a" * 64
        [IO.File]::WriteAllText($manifestPath, ("{0}  {1}{2}" -f $expectedHash, $script:ArchiveName, [Environment]::NewLine), [Text.Encoding]::UTF8)
        $parsedHash = Get-ExpectedHash -ManifestPath $manifestPath -AssetName $script:ArchiveName
        if ($parsedHash -ne $expectedHash) {
            throw "Self-test failed: checksum manifest parsing."
        }

        $missingAssetRejected = $false
        try {
            $null = Get-ExpectedHash -ManifestPath $manifestPath -AssetName "missing.zip"
        } catch {
            $missingAssetRejected = $true
        }
        if (-not $missingAssetRejected) {
            throw "Self-test failed: missing checksum entries must be rejected."
        }

        $success = Invoke-NativeProcess -FilePath $env:ComSpec -ArgumentList @("/d", "/c", "exit 0") -FailureMessage "Native command success self-test failed"
        if ($success.ExitCode -ne 0) {
            throw "Self-test failed: successful native process exit code."
        }

        $nonZeroRejected = $false
        try {
            $null = Invoke-NativeProcess -FilePath $env:ComSpec -ArgumentList @("/d", "/c", "exit 23") -FailureMessage "Native command failure self-test"
        } catch {
            $nonZeroRejected = $_.Exception.Message -match "exit code 23"
        }
        if (-not $nonZeroRejected) {
            throw "Self-test failed: non-zero native process exit codes must fail."
        }

        $safeInstallPath = Test-SafeInstallDirectory -Path (Join-Path $testRoot "safe-install")
        if ($safeInstallPath -ne [IO.Path]::GetFullPath((Join-Path $testRoot "safe-install"))) {
            throw "Self-test failed: safe install path normalization."
        }
        $rootPathRejected = $false
        try { $null = Test-SafeInstallDirectory -Path ([IO.Path]::GetPathRoot($testRoot)) } catch { $rootPathRejected = $true }
        if (-not $rootPathRejected) { throw "Self-test failed: filesystem root install paths must be rejected." }

        Add-Type -AssemblyName System.IO.Compression -ErrorAction Stop
        Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction Stop
        $validArchive = Join-Path $testRoot "valid.zip"
        $validZip = [System.IO.Compression.ZipFile]::Open($validArchive, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $entry = $validZip.CreateEntry("discord-api-trace/pyproject.toml")
            $writer = New-Object IO.StreamWriter($entry.Open())
            try { $writer.Write("test project metadata") } finally { $writer.Dispose() }
        } finally { $validZip.Dispose() }
        Assert-ReleaseArchive -ArchivePath $validArchive

        $unsafeArchive = Join-Path $testRoot "unsafe.zip"
        $unsafeZip = [System.IO.Compression.ZipFile]::Open($unsafeArchive, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $unsafeEntry = $unsafeZip.CreateEntry("discord-api-trace/../outside.txt")
            $unsafeWriter = New-Object IO.StreamWriter($unsafeEntry.Open())
            try { $unsafeWriter.Write("must be rejected") } finally { $unsafeWriter.Dispose() }
        } finally { $unsafeZip.Dispose() }
        $unsafeArchiveRejected = $false
        try { Assert-ReleaseArchive -ArchivePath $unsafeArchive } catch { $unsafeArchiveRejected = $true }
        if (-not $unsafeArchiveRejected) { throw "Self-test failed: ZIP traversal paths must be rejected." }

        $originalPath = $env:Path
        try {
            $markerPath = Join-Path $testRoot "process-only-bin"
            $env:Path = "$markerPath;$originalPath"
            Refresh-Path
            $preserved = @([string]$env:Path -split ';' | Where-Object { $_.Trim().Trim('"').TrimEnd('\') -ieq $markerPath.TrimEnd('\') }).Count -gt 0
            if (-not $preserved) {
                throw "Self-test failed: process PATH entries must survive refresh."
            }
        } finally {
            $env:Path = $originalPath
        }
    } finally {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction SilentlyContinue
    }

    Write-Ok "Installer self-tests passed."
}

function New-DesktopShortcut {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ShortcutPath,
        [Parameter(Mandatory = $true)]
        [string]$TargetPath,
        [Parameter(Mandatory = $true)]
        [string]$Arguments,
        [Parameter(Mandatory = $true)]
        [string]$WorkingDirectory,
        [Parameter(Mandatory = $true)]
        [string]$IconPath
    )

    $parent = Split-Path -Parent $ShortcutPath
    if ($parent) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($ShortcutPath)
    $shortcut.TargetPath = $TargetPath
    $shortcut.Arguments = $Arguments
    $shortcut.WorkingDirectory = $WorkingDirectory
    $shortcut.IconLocation = "$IconPath,0"
    $shortcut.Description = "Discord service health and network diagnostics"
    $shortcut.Save()
}


function Start-DesktopApp {
    $pythonw = Join-Path $script:VenvPath "Scripts\pythonw.exe"
    if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
        throw "The windowed Python launcher is missing: $pythonw"
    }

    $iconPath = Join-Path $script:InstallDir "discord_api_trace\assets\discord.ico"
    $arguments = "-m discord_api_trace.gui"
    $shortcutFailures = @()
    $startMenu = [Environment]::GetFolderPath([Environment+SpecialFolder]::Programs)
    $desktop = [Environment]::GetFolderPath([Environment+SpecialFolder]::DesktopDirectory)

    $shortcutPaths = @(
        (Join-Path $startMenu "Discord API Trace.lnk"),
        (Join-Path $desktop "Discord API Trace.lnk")
    )
    foreach ($shortcutPath in $shortcutPaths) {
        try {
            New-DesktopShortcut -ShortcutPath $shortcutPath -TargetPath $pythonw -Arguments $arguments -WorkingDirectory $script:InstallDir -IconPath $iconPath
            Write-Log -Level INFO -Message "Created desktop launcher: $shortcutPath"
        } catch {
            $detail = $_.Exception.GetBaseException().Message
            $shortcutFailures += "$shortcutPath : $detail"
            Write-Log -Level WARN -Message "Could not create shortcut '$shortcutPath': $detail"
        }
    }

    if ($shortcutFailures.Count -eq 0) {
        Write-Ok "Start Menu and Desktop shortcuts created"
    } else {
        Write-Warning "One or more shortcuts could not be created. The app is still installed."
    }

    if ($NoLaunch) {
        Write-Log -Level INFO -Message "Skipping immediate dashboard launch because -NoLaunch was requested; no startup task was created"
        return
    }

    try {
        Start-Process -FilePath $pythonw -ArgumentList @("-m", "discord_api_trace.gui") -WorkingDirectory $script:InstallDir -ErrorAction Stop | Out-Null
        Write-Ok "Discord API Trace dashboard opened"
    } catch {
        $detail = $_.Exception.GetBaseException().Message
        Write-Log -Level ERROR -Message "Could not open the desktop app: $detail"
        throw "The app is installed, but the desktop window could not be opened: $detail"
    }
}

function Install-DiscordApiTrace {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = "SilentlyContinue"
    $script:InstallDir = Test-SafeInstallDirectory -Path $script:InstallDir
    $script:VenvPath = Get-PythonVenvPath
    Write-Log -Level INFO -Message ("Dedicated Python runtime directory: {0}" -f $script:VenvPath)

    # Remove the old logon trigger before network operations so a failed
    # download cannot leave the machine with the legacy startup task enabled.
    Remove-DiscordApiTraceScheduledTasks

    $tagName = Resolve-ReleaseTag
    $python = Ensure-Python
    $assetBase = "$($script:Releases)/download/$tagName"
    $script:TempRoot = Join-Path ([IO.Path]::GetTempPath()) ("discord-api-trace-" + [Guid]::NewGuid().ToString("N"))

    try {
        $archivePath = Join-Path $script:TempRoot $script:ArchiveName
        $sumsPath = Join-Path $script:TempRoot "SHA256SUMS"
        $extractPath = Join-Path $script:TempRoot "extract"

        Write-Host ""
        Write-Host "  Discord API Trace installer" -ForegroundColor Cyan
        Write-Host "  Release: $tagName" -ForegroundColor DarkGray
        Write-Host "  Install: $script:InstallDir" -ForegroundColor DarkGray
        Write-Host "  Log: $script:LogPath" -ForegroundColor DarkGray
        Write-Host ""

        New-Item -ItemType Directory -Force -Path $script:TempRoot | Out-Null

        Write-Step "Downloading release SHA-256 manifest ..."
        Invoke-DownloadWithRetry -Uri "$assetBase/SHA256SUMS" -OutFile $sumsPath -TimeoutSec 120
        $expectedHash = Get-ExpectedHash -ManifestPath $sumsPath -AssetName $script:ArchiveName

        Write-Step "Downloading release archive ..."
        Invoke-DownloadWithRetry -Uri "$assetBase/$($script:ArchiveName)" -OutFile $archivePath -TimeoutSec 180
        $actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "SHA-256 verification failed. Expected $expectedHash, received $actualHash. Nothing was installed."
        }
        Write-Ok "SHA-256 verified ($($actualHash.Substring(0, 16))...)"
        Assert-ReleaseArchive -ArchivePath $archivePath

        Write-Step "Extracting release to a temporary directory ..."
        Expand-Archive -LiteralPath $archivePath -DestinationPath $extractPath -Force
        $sourceRoot = Join-Path $extractPath "discord-api-trace"
        $sourceProjectFile = Join-Path $sourceRoot "pyproject.toml"
        if (-not (Test-Path -LiteralPath $sourceProjectFile -PathType Leaf)) {
            throw "The release archive does not have the expected project structure (pyproject.toml is missing)."
        }
        $versionFile = Join-Path $sourceRoot "VERSION"
        if (-not (Test-Path -LiteralPath $versionFile -PathType Leaf)) { throw "The release archive is missing its VERSION file." }
        $archiveVersion = [IO.File]::ReadAllText($versionFile).Trim()
        if ($archiveVersion -notmatch '^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$') {
            throw "The release archive contains an invalid VERSION value: $archiveVersion"
        }
        if (("v" + $archiveVersion) -ne $tagName) {
            throw "Release tag $tagName does not match the archive version '$archiveVersion'."
        }
        Stop-ExistingDashboardProcesses
        New-Item -ItemType Directory -Force -Path $script:InstallDir | Out-Null

        $previousVersionFile = Join-Path $script:InstallDir "VERSION"
        if (Test-Path -LiteralPath $previousVersionFile -PathType Leaf) {
            $previousVersion = [IO.File]::ReadAllText($previousVersionFile).Trim()
            if ($previousVersion -ne $archiveVersion) {
                Write-Step ("Updating existing installation from {0} to {1} ..." -f $previousVersion, $archiveVersion)
            }
        }

        $packageDirectory = Join-Path $script:InstallDir "discord_api_trace"
        if (Test-Path -LiteralPath $packageDirectory) {
            $existingPackage = Get-Item -LiteralPath $packageDirectory -Force
            if (($existingPackage.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Refusing to replace a package directory that is a reparse point: $packageDirectory"
            }
            if (-not $existingPackage.PSIsContainer) {
                throw "The installed package path is not a directory: $packageDirectory"
            }
            Write-Step "Replacing the previous Discord API Trace package tree ..."
            Remove-Item -LiteralPath $packageDirectory -Recurse -Force -ErrorAction Stop
        }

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

        $venvPath = $script:VenvPath
        $venvPython = New-PythonVirtualEnvironment -Python $python -Path $venvPath

        # pip resolves editable relative paths from the current working directory.
        # Always run pip from the installed project root, not the caller's directory.
        Push-Location -LiteralPath $script:InstallDir
        try {
            if (-not (Test-Path -LiteralPath ".\pyproject.toml" -PathType Leaf)) {
                throw "The installer entered '$((Get-Location).Path)', but pyproject.toml is missing there."
            }

            Write-Step "Upgrading pip and installing the core Python monitor ..."
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--retries", "5", "--timeout", "30", "--upgrade", "pip") -FailureMessage "Could not upgrade pip in the project virtual environment"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--retries", "5", "--timeout", "30", "--upgrade", ".") -FailureMessage "Could not install the core Python monitor from $script:InstallDir"

            Write-Step "Installing optional HTTP / SOCKS proxy support ..."
            $proxyInstall = Invoke-NativeProcess -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--retries", "5", "--timeout", "30", "--upgrade", ".[proxy]") -FailureMessage "Optional proxy dependency installation failed" -AllowFailure -ShowOutput
            if ($proxyInstall.ExitCode -eq 0) {
                Write-Ok "Optional HTTP / SOCKS proxy support installed"
            } else {
                Write-Log -Level WARN -Message "Optional SOCKS proxy dependencies could not be installed; HTTP proxy support remains available."
                Write-Warning "Optional SOCKS proxy support could not be installed. Core monitoring and HTTP proxy support remain available."
            }

            Write-Step "Installing optional QUIC / HTTP/3 support ..."
            $quicInstall = Invoke-NativeProcess -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--retries", "5", "--timeout", "30", "--upgrade", ".[quic]") -FailureMessage "Optional QUIC dependency installation failed" -AllowFailure -ShowOutput
            if ($quicInstall.ExitCode -eq 0) {
                Write-Ok "Optional QUIC / HTTP/3 support installed"
            } else {
                Write-Log -Level WARN -Message ("Optional QUIC / HTTP/3 support could not be installed (exit code {0}); the core monitor remains installed." -f $quicInstall.ExitCode)
                Write-Warning "Optional QUIC / HTTP/3 support could not be installed. Core monitoring and the dashboard will still work; QUIC probes will be marked unavailable."
            }
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "check") -FailureMessage "The Python environment contains inconsistent package dependencies"

            Write-Step "Verifying the installed package version ..."
            $versionCheckCode = "import sys, discord_api_trace; actual=discord_api_trace.__version__; print('Installed package version:', actual); raise SystemExit(0 if actual == sys.argv[1] else 1)"
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-c", $versionCheckCode, $archiveVersion) -FailureMessage "The imported Python package version does not match the downloaded release"

            Write-Step "Verifying the monitor CLI ..."
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "discord_api_trace", "--version") -FailureMessage "The Python package installed but its CLI verification failed"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-c", "import discord_api_trace, httpx, rich, truststore, websockets; print('Python runtime dependencies verified.')") -FailureMessage "The monitor runtime dependencies could not be imported"
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-c", "from pathlib import Path; import discord_api_trace.gui as gui; assert (Path(gui.__file__).parent / 'web' / 'index.html').is_file(); print('Cross-platform web dashboard assets verified.')") -FailureMessage "The cross-platform dashboard assets were not installed correctly."
            $windowedPython = Join-Path $venvPath "Scripts\pythonw.exe"
            if (-not (Test-Path -LiteralPath $windowedPython -PathType Leaf)) {
                throw "The windowed Python launcher is missing: $windowedPython"
            }
        } finally {
            Pop-Location
        }

        $launcher = Join-Path $script:InstallDir "discord-api-trace.cmd"
        @'
@echo off
setlocal
if defined LOCALAPPDATA (
  set "TRACE_VENV=%LOCALAPPDATA%\Programs\discord-api-trace\.venv"
) else (
  set "TRACE_VENV=%USERPROFILE%\AppData\Local\Programs\discord-api-trace\.venv"
)
cd /d "%~dp0"
"%TRACE_VENV%\Scripts\python.exe" -m discord_api_trace %*
exit /b %ERRORLEVEL%
'@ | Set-Content -LiteralPath $launcher -Encoding ASCII

        Add-InstallDirectoryToPath

        Write-Ok "Installed to $script:InstallDir"
        Write-Ok "Desktop dashboard, network diagnostics and QUIC support are ready"
        Write-Host ""
        Write-Host "  Discord API Trace is available from the Desktop and Start Menu." -ForegroundColor Cyan
        Write-Host "  The main dashboard opens automatically after installation." -ForegroundColor White
        Write-Host "  Data: $env:LOCALAPPDATA\discord-api-trace" -ForegroundColor DarkGray
        Write-Host "  Log:  $script:LogPath" -ForegroundColor DarkGray
        Write-Log -Level INFO -Message "Installation completed successfully"
        # Re-scan after replacing the package and stopping older processes so
        # no previous release can leave a logon-triggered task behind.
        Remove-DiscordApiTraceScheduledTasks
        Start-DesktopApp
    } finally {
        if ($script:TempRoot -and (Test-Path -LiteralPath $script:TempRoot)) {
            Remove-Item -LiteralPath $script:TempRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
        $script:TempRoot = $null
    }
}

try {
    Write-Log -Level INFO -Message "Installer started"
    Write-Log -Level INFO -Message "Install directory: $script:InstallDir"

    if ($SelfTest) {
        Invoke-InstallerSelfTests
    } else {
        Install-DiscordApiTrace
    }

    # Self-tests intentionally execute a failing native process. Restore a
    # successful script exit status after all checks and installation steps pass.
    $global:LASTEXITCODE = 0
} catch {
    Write-Bad $_.Exception.GetBaseException().Message
    Write-Log -Level ERROR -Message ("Installer failed: " + $_.Exception.ToString())
    Wait-OnInstallerFailure
    throw
}
