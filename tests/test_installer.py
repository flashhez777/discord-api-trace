from pathlib import Path


def test_installer_runs_pip_from_project_root():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    project_root_push = installer.index("Push-Location -LiteralPath $script:InstallDir")
    pip_install = installer.index(
        '"-m", "pip", "install", "--disable-pip-version-check", "--retries", "5", "--timeout", "30", "--upgrade", "."'
    )
    pop_location = installer.index("Pop-Location", pip_install)

    assert project_root_push < pip_install < pop_location
    assert 'Test-Path -LiteralPath ".\\pyproject.toml" -PathType Leaf' in installer


def test_installer_no_longer_requires_node_for_a_python_runtime():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "Find-Node" not in installer
    assert "npm.cmd" not in installer
    assert "Node.js" not in installer


def test_installer_writes_a_timestamped_persistent_log():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "Write-Log" in installer
    assert "installer-{0}.log" in installer
    assert "LogPath" in installer


def test_installer_checks_project_metadata_after_copy():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert 'Join-Path $script:InstallDir "pyproject.toml"' in installer
    assert "Project files were not copied correctly" in installer


def test_installer_checks_checksum_and_runs_cli_self_test():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "Get-FileHash -Algorithm SHA256" in installer
    assert "Get-ExpectedHash" in installer
    assert "SHA-256 verification failed" in installer
    assert '"-m", "discord_api_trace", "--version"' in installer


def test_installer_has_a_network_free_self_test_mode():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "[switch]$SelfTest" in installer
    assert "Invoke-InstallerSelfTests" in installer
    assert "no downloads or system changes" in installer
    assert "$global:LASTEXITCODE = 0" in installer


def test_installer_uses_a_native_process_exit_code_helper():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Invoke-NativeProcess" in installer
    assert 'Get-Variable -Name "PSNativeCommandUseErrorActionPreference"' in installer
    assert 'Set-Variable -Name "PSNativeCommandUseErrorActionPreference"' in installer
    assert "if ($exitCode -ne 0 -and -not $AllowFailure)" in installer


def test_path_refresh_preserves_process_path_entries():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "$processPath = $env:Path" in installer
    assert "foreach ($value in @($machinePath, $userPath, $processPath))" in installer
    assert "function Add-InstallDirectoryToPath" in installer


def test_installer_verifies_websocket_telemetry_dependency():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "import discord_api_trace, httpx, rich, truststore, websockets" in installer



def test_installer_launches_single_browser_dashboard_without_a_console_window():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "[switch]$NoLaunch" in installer
    assert "function Start-DesktopApp" in installer
    assert "function New-DesktopShortcut" in installer
    assert 'Join-Path $script:VenvPath "Scripts\\pythonw.exe"' in installer
    assert 'Start-Process -FilePath $pythonw' in installer
    assert "Start Menu and Desktop shortcuts created" in installer
    assert "Start-MonitorWindow" not in installer
    assert '"-NoExit"' not in installer



def test_windows_installer_removes_discord_api_trace_tasks_before_and_after_install():
    installer = Path("install.ps1").read_text(encoding="utf-8")
    install_start = installer.index("function Install-DiscordApiTrace {")
    install_body = installer[install_start:]

    assert install_body.index("Remove-DiscordApiTraceScheduledTasks") < install_body.index("Resolve-ReleaseTag")
    assert install_body.count("Remove-DiscordApiTraceScheduledTasks") >= 2
    assert install_body.index("Stop-ExistingDashboardProcesses") > install_body.index("Release tag $tagName does not match")
    cleanup = installer[installer.index("function Remove-DiscordApiTraceScheduledTasks {"):installer.index("function Add-InstallDirectoryToPath {")]
    assert "Stop-ExistingDashboardProcesses" not in cleanup


def test_windows_installer_never_registers_startup_tasks_and_only_cleans_legacy_app_tasks():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Remove-DiscordApiTraceScheduledTasks" in installer
    assert "function Test-DiscordApiTraceScheduledTaskIdentity" in installer
    assert 'New-Object -ComObject "Schedule.Service"' in installer
    assert ".GetFolders(0)" in installer
    assert ".GetTasks(1)" in installer
    assert "$registeredTask.Stop(0)" in installer
    assert "$folder.DeleteTask($taskName, 0)" in installer
    assert "discord_api_trace\\.gui" in installer
    assert "Discord API Trace(?:\\s|$)" in installer
    assert "Remove-DiscordApiTraceScheduledTasks" in installer
    assert "Register-ScheduledTask" not in installer
    assert "Register-StartupTask" not in installer
    assert "New-ScheduledTaskAction" not in installer
    assert "New-ScheduledTaskTrigger" not in installer
    assert "New-ScheduledTaskPrincipal" not in installer
    assert "New-ScheduledTaskSettingsSet" not in installer
    assert "Start-ScheduledTask" not in installer
    assert "schtasks.exe" not in installer
    assert "Set-ScheduledTask" not in installer
    assert "RunOnce" not in installer
    assert "CurrentVersion\\\\Run" not in installer
    assert "\\\\Microsoft\\\\Windows\\\\Start Menu\\\\Programs\\\\Startup" not in installer
    assert "Start-Process -FilePath $pythonw" in installer
    assert "no startup task was created" in installer



def test_powershell_installer_preflights_paths_retries_downloads_and_validates_archives():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Test-SafeInstallDirectory" in installer
    assert "function Invoke-DownloadWithRetry" in installer
    assert "function Assert-ReleaseArchive" in installer
    assert "Remove-DiscordApiTraceScheduledTasks" in installer
    assert "Invoke-DownloadWithRetry -Uri" in installer
    assert "Assert-ReleaseArchive -ArchivePath" in installer


def test_shell_installer_validates_targets_and_release_archive_entries():
    installer = Path("install.sh").read_text(encoding="utf-8")

    assert "validate_install_paths()" in installer
    assert "validate_archive_entries()" in installer
    assert "expected_sha256()" in installer
    assert "conflicting checksums" in installer
    assert "validate_install_paths" in installer
    assert "validate_archive_entries" in installer


def test_shell_installer_escapes_macos_launch_agent_paths():
    installer = Path("install.sh").read_text(encoding="utf-8")

    assert "systemd_quote()" not in installer
    assert "xml_escape()" in installer
    assert '<string>$(xml_escape "$gui_path")</string>' in installer
    assert '<string>$(xml_escape "$INSTALL_DIR")</string>' in installer


def test_shell_installer_uses_release_version_in_macos_bundle():
    installer = Path("install.sh").read_text(encoding="utf-8")

    assert 'APP_VERSION="$(tr -d \'[:space:]\' < "$project_root/VERSION")"' in installer
    assert '<string>0.11.1</string>' not in installer


def test_shell_installer_refuses_to_overwrite_unrelated_launcher_files():
    installer = Path("install.sh").read_text(encoding="utf-8")

    assert "gui_link" in installer
    assert "Refusing to overwrite an existing non-symlink" in installer



def test_windows_installer_prefers_ci_tested_python_and_checks_environment():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert '@{ Exe = "py"; Args = @("-3.12") }' in installer
    assert '@{ Exe = "py"; Args = @("-3.11") }' in installer
    assert '("-m", "pip", "check")' in installer
    assert "Refusing to install directly into the current user's profile root" in installer


def test_both_installers_treat_quic_as_optional_after_core_package_install():
    powershell = Path("install.ps1").read_text(encoding="utf-8")
    shell = Path("install.sh").read_text(encoding="utf-8")

    assert '"--upgrade", "."' in powershell
    assert '"--upgrade", ".[quic]"' in powershell
    assert "-AllowFailure -ShowOutput" in powershell
    assert '"$INSTALL_DIR"' in shell
    assert '"$INSTALL_DIR[quic]"' in shell
    assert "run_optional_logged" in shell
    assert "Optional QUIC / HTTP/3 dependency installation" in shell


def test_shell_installer_validates_zip_symlinks_and_uses_unique_launcher_temps():
    installer = Path("install.sh").read_text(encoding="utf-8")

    assert "zipfile.ZipFile" in installer
    assert "stat.S_ISLNK(mode)" in installer
    assert "casefold()" in installer
    assert '"$command_path.tmp.$$"' in installer
    assert '"$gui_link.tmp.$$"' in installer
    assert "installer-" in installer



def test_application_version_metadata_is_synchronized():
    version = Path("VERSION").read_text(encoding="utf-8").strip()
    project = Path("pyproject.toml").read_text(encoding="utf-8")
    package = Path("discord_api_trace/__init__.py").read_text(encoding="utf-8")
    html = Path("discord_api_trace/web/index.html").read_text(encoding="utf-8")
    worker = Path("discord_api_trace/web/sw.js").read_text(encoding="utf-8")
    readme = Path("README.md").read_text(encoding="utf-8")

    assert 'version = "' + version + '"' in project
    assert '__version__ = "' + version + '"' in package
    assert "Version " + version in html
    assert 'id="footer-version">' + version + "</span>" in html
    assert "discord-api-trace-pwa-v" + version in worker
    assert "- **Version:** `" + version + "`" in readme


def test_windows_installer_keeps_failure_visible_when_console_would_close():
    installer = Path('install.ps1').read_text(encoding='utf-8')

    assert '[switch]$NoPause' in installer
    assert 'function Wait-OnInstallerFailure' in installer
    assert 'Wait-OnInstallerFailure' in installer
    assert 'Press Enter to close this window' in installer
    assert '[Console]::IsInputRedirected' in installer


def test_windows_installer_diagnoses_and_recovers_python_virtual_environment_creation():
    installer = Path('install.ps1').read_text(encoding='utf-8')

    assert 'function New-PythonVirtualEnvironment' in installer
    assert 'function Test-PythonVenvSupport' in installer
    assert 'import sys, venv, ensurepip' in installer
    assert "@('-m', 'venv', $fullVenvPath)" in installer
    assert 'Scripts\\python.exe' in installer
    assert 'Scripts\\pythonw.exe' in installer
    assert 'Removing incomplete virtual environment' in installer
    assert 'Could not create a working venv in the dedicated runtime directory' in installer
    assert 'Controlled Folder Access' in installer
    assert 'new virtual-environment Python failed its startup check' in installer


def test_windows_python_selection_smoke_tests_real_venv_launchers_before_install():
    installer = Path('install.ps1').read_text(encoding='utf-8')

    assert 'function Test-PythonVenvSupport' in installer
    assert "'-m', 'venv', $probePath" in installer
    assert "'-m', 'pip', '--version'" in installer
    assert 'Scripts\\pythonw.exe' in installer
    assert 'could not create a working Windows venv' in installer
    assert 'standard Python 3.12 distribution' in installer


def test_posix_installers_keep_errors_visible_and_smoke_test_python_venvs():
    installer = Path('install.sh').read_text(encoding='utf-8')

    assert 'probe_python_venv()' in installer
    assert 'MINGW*|MSYS*|CYGWIN*' in installer
    assert 'Skipped POSIX Python venv smoke test under a Windows compatibility shell' in installer
    assert 'No Python 3.11+ runtime passed the virtual-environment and pip smoke test' in installer
    assert 'python_command" -m venv "$probe_dir"' in installer
    assert '"$probe_python" -m pip --version' in installer
    assert 'sudo apt-get install python3-venv' in installer
    assert 'run_logged()' in installer
    assert 'trap on_exit EXIT' in installer
    assert 'Press Enter to close this terminal' in installer
    assert '--no-pause' in installer
    assert 'venv --clear' in installer


def test_ios_pwa_surfaces_startup_offline_and_service_worker_errors():
    app = Path('discord_api_trace/web/app.js').read_text(encoding='utf-8')
    html = Path('discord_api_trace/web/index.html').read_text(encoding='utf-8')

    assert 'function setupRuntimeDiagnostics()' in app
    assert "addEventListener('unhandledrejection'" in app
    assert "addEventListener('offline'" in app
    assert 'Offline cache unavailable' in app
    assert 'reportRuntimeError("Dashboard startup failed", error)' in app
    assert 'No Python installer or local agent is required' in app
    assert 'no Python download or virtual environment is needed' in html

def test_installers_replace_stale_package_tree_and_verify_imported_release_version():
    powershell = Path("install.ps1").read_text(encoding="utf-8")
    shell = Path("install.sh").read_text(encoding="utf-8")

    assert "Replacing the previous Discord API Trace package tree" in powershell
    assert "Refusing to replace a package directory that is a reparse point" in powershell
    assert "Installed package version:" in powershell
    assert "Replacing the previous Discord API Trace package tree" in shell
    assert 'rm -rf "$INSTALL_DIR/discord_api_trace"' in shell
    assert "Installed package version:" in shell


def test_installers_install_optional_socks_proxy_support():
    powershell = Path("install.ps1").read_text(encoding="utf-8")
    shell = Path("install.sh").read_text(encoding="utf-8")
    project = Path("pyproject.toml").read_text(encoding="utf-8")

    assert '".[proxy]"' in powershell
    assert '"$INSTALL_DIR[proxy]"' in shell
    assert 'websockets>=15,<18' in project
    assert 'python-socks[asyncio]' in project
    assert 'socksio' in project

def test_windows_installer_stops_installed_venv_processes_even_without_a_running_task():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Stop-ExistingDashboardProcesses" in installer
    assert "Get-CimInstance -ClassName Win32_Process" in installer
    assert "ExecutablePath" in installer
    assert "Stop-Process -Id" in installer
    assert "Stop-ExistingDashboardProcesses" in installer


def test_windows_installer_smoke_tests_destination_filesystem_and_falls_back_to_supported_python():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "[string]$ProbeParent" in installer
    assert "-ProbeParent $parent" in installer
    assert "Find-Python -SupportedOnly -ExcludeVersion" in installer
    assert "Python.Python.3.12" in installer
    assert "Removing incomplete virtual environment" in installer
    assert "Could not create a working venv in the dedicated runtime directory" in installer



def test_windows_python_selection_defers_venv_validation_until_install_filesystem():
    installer = Path("install.ps1").read_text(encoding="utf-8")
    start = installer.index("function Find-Python")
    end = installer.index("function Ensure-Python", start)
    selection = installer[start:end]

    assert "Test-PythonVenvSupport" not in selection
    assert "Selected Python {0} using the actual interpreter executable" in selection
    assert "function Install-PythonRuntime" in installer
    assert 'ArgumentList @("help", "install")' in installer
    assert '"install", "--force", $PythonVersion' in installer



def test_windows_installer_bootstraps_the_official_python_install_manager():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Add-PythonManagerPaths" in installer
    assert "function Get-PythonInstallManagerCommand" in installer
    assert "function Install-PythonManager" in installer
    assert '"install", "9NQ7512CXL7T"' in installer
    assert "Add-AppxPackage -AppInstallerFile" in installer
    assert "https://www.python.org/ftp/python/pymanager/pymanager.appinstaller" in installer
    assert "PYTHON_MANAGER_CONFIRM" in installer
    assert "PYTHON_MANAGER_AUTOMATIC_INSTALL" in installer


def test_windows_installer_supports_manager_managed_python_315_and_314():
    installer = Path("install.ps1").read_text(encoding="utf-8")
    start = installer.index("function Find-Python")
    end = installer.index("function Add-PythonManagerPaths", start)
    selection = installer[start:end]

    assert '@{ Exe = "pymanager"; Args = @("exec", "-V:3.15") }' in selection
    assert '@{ Exe = "py"; Args = @("exec", "-V:3.14") }' in selection
    assert 'Install-PythonRuntime -PythonVersion $fallbackVersion' in installer


def test_windows_python_venv_recovery_can_replace_the_failed_runtime_once():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert '$isCleanReplacement = (' in installer
    assert '$fallbackVersion -eq $excludeVersion' in installer
    assert "runtimeProvisionAttempts" in installer
    assert '$provisionVersions = @($excludeVersion, "3.15", "3.14", "3.12", "3.11")' in installer
    assert "was detected, but its test virtual environment could not be created" not in installer


def test_windows_installer_resolves_launcher_to_the_actual_python_executable():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Resolve-PythonRuntime" in installer
    assert "sys.executable" in installer
    assert "PYTHON_EXE=" in installer
    assert "PYTHON_VERSION=" in installer
    assert "Resolve-PythonRuntime -FilePath $application.Source" in installer
    assert "selectedExe = [IO.Path]::GetFullPath($reportedExe)" in installer
    assert "selectedArgs = @()" in installer
    assert 'Resolve-PythonRuntime -FilePath $manager.Source -ArgumentList @("exec", "-V:$fallbackVersion")' in installer


def test_windows_installer_keeps_python_venv_in_local_appdata_not_the_project_folder():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "function Get-PythonVenvPath" in installer
    assert "$script:VenvPath = Get-PythonVenvPath" in installer
    assert '$programsRoot = Join-Path $localDataRoot "Programs"' in installer
    assert 'Join-Path $runtimeRoot ".venv"' in installer
    assert '$venvPath = $script:VenvPath' in installer
    assert 'New-PythonVirtualEnvironment -Python $python -Path $venvPath' in installer
    assert 'Join-Path $script:VenvPath "Scripts\\pythonw.exe"' in installer
    assert 'Join-Path $script:InstallDir ".venv\\Scripts"' in installer
    assert "TRACE_VENV=%LOCALAPPDATA%\\Programs\\discord-api-trace\\.venv" in installer
    assert "The dedicated Python runtime directory is not writable:" in installer
    assert "Dedicated Python runtime directory:" in installer
    assert "Checking Python {0} against the dedicated runtime filesystem" in installer


def test_windows_installer_stops_processes_from_legacy_and_external_venvs():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "Stop both the legacy in-project venv and the new LocalAppData runtime." in installer
    assert "$scriptsDirectories += (Join-Path $script:VenvPath \"Scripts\")" in installer
    assert "foreach ($scriptsRoot in $scriptsRoots)" in installer


def test_windows_installer_logger_accepts_empty_native_output_lines():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "[AllowEmptyString()]" in installer
    assert "[AllowNull()]" in installer
    assert "[object]$Message" in installer
    assert "$Message = [string]$Message" in installer
    assert 'Write-Log -Level INFO -Message ""' in installer
    assert 'Write-Log -Level INFO -Message $null' in installer
    assert "empty message self-test" in installer
