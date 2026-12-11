from pathlib import Path


def test_installer_runs_pip_from_project_root():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    project_root_push = installer.index("Push-Location -LiteralPath $script:InstallDir")
    pip_install = installer.index(
        '"-m", "pip", "install", "--disable-pip-version-check", "--upgrade", ".[quic]"'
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
    assert '.venv\\Scripts\\pythonw.exe' in installer
    assert 'Start-Process -FilePath $pythonw' in installer
    assert "Start Menu and Desktop shortcuts created" in installer
    assert "Start-MonitorWindow" not in installer
    assert '"-NoExit"' not in installer



def test_windows_installer_registers_always_running_logon_task():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert "Register-StartupTask" in installer
    assert "New-ScheduledTaskTrigger -AtLogOn" in installer
    assert "-RestartCount 99" in installer
    assert "Start-ScheduledTask -TaskName" in installer
    assert "Skipping immediate dashboard launch" in installer
