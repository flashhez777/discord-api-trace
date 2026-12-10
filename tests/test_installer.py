from pathlib import Path


def test_installer_installs_editable_project_from_install_root():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    project_root_push = installer.index('Push-Location -LiteralPath $InstallDir')
    pip_install = installer.index('& $venvPython -m pip install --disable-pip-version-check -e ".[dev]"')
    pop_location = installer.index("Pop-Location", pip_install)

    assert project_root_push < pip_install < pop_location
    assert 'Test-Path -LiteralPath ".\\pyproject.toml" -PathType Leaf' in installer


def test_installer_checks_project_metadata_after_copy():
    installer = Path("install.ps1").read_text(encoding="utf-8")

    assert 'Join-Path $InstallDir "pyproject.toml"' in installer
    assert "Project files were not copied correctly" in installer
