#Requires -Version 5.1
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:USERPROFILE "discord-api-trace"),
    [string]$Version = $env:DISCORD_API_TRACE_TAG,
    [string]$LogPath,
    [switch]$SelfTest,
    [switch]$NoLaunch
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$script:Owner = "flashhez777"
$script:Repo = "discord-api-trace"
$script:Releases = "https://github.com/$($script:Owner)/$($script:Repo)/releases"
$script:ArchiveName = "discord-api-trace.zip"
$script:InstallDir = [IO.Path]::GetFullPath($InstallDir)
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
        [string]$Message
    )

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
        throw "$FailureMessage (exit code $exitCode). See installer log: $script:LogPath"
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

function Find-Python {
    $candidates = @(
        @{ Exe = "py"; Args = @("-3") },
        @{ Exe = "python"; Args = @() },
        @{ Exe = "python3"; Args = @() }
    )

    foreach ($candidate in $candidates) {
        $application = Get-Command $candidate.Exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -eq $application) {
            continue
        }

        $invokeArgs = @($candidate.Args) + @(
            "-c",
            "import sys; print('%d.%d.%d' % sys.version_info[:3]); sys.exit(0 if sys.version_info >= (3, 11) else 1)"
        )
        $probe = Invoke-NativeProcess -FilePath $application.Source -ArgumentList $invokeArgs -FailureMessage "Python version probe failed" -AllowFailure

        if ($probe.ExitCode -eq 0) {
            $version = [string]($probe.Output | Select-Object -Last 1)
            return @{
                Exe = $application.Source
                Args = @($candidate.Args)
                Version = $version
            }
        }

        Write-Log -Level DEBUG -Message ("Rejected Python candidate {0}: {1}" -f $application.Source, (($probe.Output | ForEach-Object { [string]$_ }) -join " "))
    }

    return $null
}

function Ensure-Python {
    Refresh-Path
    $python = Find-Python

    if (-not $python) {
        $winget = Get-Command "winget" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -eq $winget) {
            throw "Python 3.11+ is required. Install it from https://www.python.org/downloads/ and rerun this installer."
        }

        Write-Step "Installing Python 3.12 with winget ..."
        Invoke-LoggedCommand -FilePath $winget.Source -ArgumentList @("install", "--exact", "--id", "Python.Python.3.12", "--silent", "--accept-package-agreements", "--accept-source-agreements") -FailureMessage "winget could not install Python. Install Python 3.11+ and rerun this installer"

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
    Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction SilentlyContinue
    $archive = [System.IO.Compression.ZipFile]::OpenRead($ArchivePath)
    try {
        $hasProjectFile = $false
        foreach ($entry in $archive.Entries) {
            $entryName = $entry.FullName.Replace('\', '/')
            $isUnsafe = [IO.Path]::IsPathRooted($entryName)
            $isUnsafe = $isUnsafe -or ($entryName -match '^[A-Za-z]:')
            $isUnsafe = $isUnsafe -or ($entryName -notmatch '^discord-api-trace/')
            $isUnsafe = $isUnsafe -or ($entryName -match '(^|/)\.\.?(/|$)')
            if ($isUnsafe) {
                throw "The release archive contains an unsafe path: $($entry.FullName)"
            }
            $unixType = (($entry.ExternalAttributes -shr 16) -band 0xF000)
            if ($unixType -eq 0xA000) {
                throw "The release archive contains a symbolic link: $($entry.FullName)"
            }
            if ($entryName -eq "discord-api-trace/pyproject.toml") { $hasProjectFile = $true }
        }
        if (-not $hasProjectFile) {
            throw "The release archive does not contain discord-api-trace/pyproject.toml."
        }
    } finally { $archive.Dispose() }
}

function Stop-ExistingStartupTask {
    $taskName = "Discord API Trace Dashboard"
    if (-not (Get-Command -Name "Get-ScheduledTask" -ErrorAction SilentlyContinue)) { return }
    $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
    if ($null -eq $task) { return }
    $taskState = [string]$task.State
    if ($taskState -ne "Running") { return }

    Write-Step "Stopping the existing dashboard before updating its files ..."
    try {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction Stop
        for ($attempt = 0; $attempt -lt 15; $attempt++) {
            Start-Sleep -Milliseconds 500
            $task = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
            if ($null -eq $task) { Write-Ok "Existing dashboard task stopped"; return }
            $taskState = [string]$task.State
            if ($taskState -ne "Running") { Write-Ok "Existing dashboard task stopped"; return }
        }
        throw "The task is still running after the stop request."
    } catch {
        throw "Could not stop the existing dashboard task before updating. Close Discord API Trace and retry. Details: $($_.Exception.GetBaseException().Message)"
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

        Add-Type -AssemblyName System.IO.Compression.FileSystem -ErrorAction SilentlyContinue
        $validArchive = Join-Path $testRoot "valid.zip"
        $validZip = [System.IO.Compression.ZipFile]::Open($validArchive, [System.IO.Compression.ZipArchiveMode]::Create)
        try {
            $entry = $validZip.CreateEntry("discord-api-trace/pyproject.toml")
            $writer = New-Object IO.StreamWriter($entry.Open())
            try { $writer.Write("test project metadata") } finally { $writer.Dispose() }
        } finally { $validZip.Dispose() }
        Assert-ReleaseArchive -ArchivePath $validArchive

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


function Register-StartupTask {
    $pythonw = Join-Path $script:InstallDir ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path -LiteralPath $pythonw -PathType Leaf)) {
        throw "The background dashboard executable is missing: $pythonw"
    }

    $taskName = "Discord API Trace Dashboard"
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    try {
        $action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m discord_api_trace.gui" -WorkingDirectory $script:InstallDir
        $trigger = New-ScheduledTaskTrigger -AtLogOn -User $identity
        $principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
        $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RestartCount 99 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description "Starts Discord API Trace's loopback-only local dashboard and telemetry monitor at user logon; restarts it after failures." -Force | Out-Null
        Write-Ok "Automatic startup configured (sign-in trigger with restart-on-failure)"
        return $taskName
    } catch {
        $detail = $_.Exception.GetBaseException().Message
        Write-Log -Level WARN -Message "Could not register the persistent startup task: $detail"
        Write-Warning "Automatic background startup could not be configured: $detail"
        return $null
    }
}

function Start-DesktopApp {
    $pythonw = Join-Path $script:InstallDir ".venv\Scripts\pythonw.exe"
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

    $startupTask = Register-StartupTask
    if ($NoLaunch) {
        Write-Log -Level INFO -Message "Skipping immediate dashboard launch because -NoLaunch was requested; the logon task remains enabled"
        return
    }

    $startedByTask = $false
    if ($startupTask) {
        try {
            Start-ScheduledTask -TaskName $startupTask -ErrorAction Stop
            $startedByTask = $true
            Write-Ok "Background dashboard started; Windows will restart it after failures"
        } catch {
            Write-Log -Level WARN -Message ("Scheduled task start failed; using direct launch: " + $_.Exception.GetBaseException().Message)
        }
    }

    if (-not $startedByTask) {
        try {
            Start-Process -FilePath $pythonw -ArgumentList @("-m", "discord_api_trace.gui") -WorkingDirectory $script:InstallDir -ErrorAction Stop | Out-Null
            Write-Ok "Discord API Trace dashboard opened"
        } catch {
            $detail = $_.Exception.GetBaseException().Message
            Write-Log -Level ERROR -Message "Could not open the desktop app: $detail"
            throw "The app is installed, but the desktop window could not be opened: $detail"
        }
    }
}

function Install-DiscordApiTrace {
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
    $ProgressPreference = "SilentlyContinue"
    $script:InstallDir = Test-SafeInstallDirectory -Path $script:InstallDir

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
        Stop-ExistingStartupTask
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

        Write-Step "Creating or refreshing the Python virtual environment ..."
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
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip") -FailureMessage "Could not upgrade pip in the project virtual environment"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", ".[quic]") -FailureMessage "Could not install the Python monitor and optional QUIC networking stack from $script:InstallDir"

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
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m discord_api_trace %*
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
    throw
}
 -or "v$archiveVersion" -ne $tagName) {
            throw "Release tag $tagName does not match the archive version '$archiveVersion'."
        }
        Stop-ExistingStartupTask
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

        Write-Step "Creating or refreshing the Python virtual environment ..."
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
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip") -FailureMessage "Could not upgrade pip in the project virtual environment"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", ".[quic]") -FailureMessage "Could not install the Python monitor and optional QUIC networking stack from $script:InstallDir"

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
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m discord_api_trace %*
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
    throw
}
) {
            throw "The release archive contains an invalid VERSION value: $archiveVersion"
        }
        if (("v" + $archiveVersion) -ne $tagName) {
            throw "Release tag $tagName does not match the archive version '$archiveVersion'."
        }
        Stop-ExistingStartupTask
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

        Write-Step "Creating or refreshing the Python virtual environment ..."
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
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip") -FailureMessage "Could not upgrade pip in the project virtual environment"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", ".[quic]") -FailureMessage "Could not install the Python monitor and optional QUIC networking stack from $script:InstallDir"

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
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m discord_api_trace %*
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
    throw
}
 -or "v$archiveVersion" -ne $tagName) {
            throw "Release tag $tagName does not match the archive version '$archiveVersion'."
        }
        Stop-ExistingStartupTask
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

        Write-Step "Creating or refreshing the Python virtual environment ..."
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
            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", "pip") -FailureMessage "Could not upgrade pip in the project virtual environment"

            Invoke-LoggedCommand -FilePath $venvPython -ArgumentList @("-m", "pip", "install", "--disable-pip-version-check", "--upgrade", ".[quic]") -FailureMessage "Could not install the Python monitor and optional QUIC networking stack from $script:InstallDir"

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
cd /d "%~dp0"
"%~dp0.venv\Scripts\python.exe" -m discord_api_trace %*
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
    throw
}
