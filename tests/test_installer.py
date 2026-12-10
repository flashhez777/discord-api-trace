from pathlib import Path


def test_installer_runs_pip_from_project_root():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    project_root_push = installer.index("Push-Location -LiteralPath $script:InstallDir")
    pip_arguments = installer.index('"--disable-pip-version-check", "-e", "."')
    pop_location = installer.index("Pop-Location", pip_arguments)

    assert project_root_push < pip_arguments < pop_location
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
    assert "SHA-256 verification failed" in installer
    assert '"-m", "discord_api_trace", "--version"' in installer
