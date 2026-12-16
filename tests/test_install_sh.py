from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "install.sh"


def test_shell_installer_has_a_network_free_self_test():
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is not installed on this runner")

    result = subprocess.run(
        [bash, str(INSTALLER), "--self-test"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )

    assert "self-test passed" in result.stdout
    assert "no downloads or system changes" in result.stdout


def test_shell_installer_passes_bash_syntax_check():
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("Bash is not installed on this runner")

    subprocess.run([bash, "-n", str(INSTALLER)], cwd=ROOT, check=True)


def test_shell_installer_verifies_release_archive_checksum_before_extraction():
    installer = INSTALLER.read_text(encoding="utf-8")

    assert 'RELEASE_BASE="https://github.com/${REPOSITORY}/releases/latest/download"' in installer
    assert 'ARCHIVE_URL="${RELEASE_BASE}/discord-api-trace.zip"' in installer
    assert 'CHECKSUM_URL="${RELEASE_BASE}/SHA256SUMS"' in installer
    assert "sha256sum" in installer
    assert "shasum -a 256" in installer
    assert "SHA-256 verification failed" in installer
    assert "unzip -tq" in installer


def test_shell_installer_launches_the_cross_platform_dashboard_without_a_terminal():
    installer = INSTALLER.read_text(encoding="utf-8")

    assert "create_desktop_shortcut" in installer
    assert "launch_desktop_dashboard" in installer
    assert 'discord-api-trace-gui' in installer
    assert "discord-api-trace-watch.sh" not in installer
    assert "launch_monitor_terminal" not in installer



def test_shell_installer_supports_no_launch_and_custom_install_paths():
    installer = INSTALLER.read_text(encoding="utf-8")

    assert "--no-launch" in installer
    assert "--install-dir" in installer
    assert "--bin-dir" in installer
    assert "DISCORD_API_TRACE_INSTALL_DIR" in installer
    assert "DISCORD_API_TRACE_BIN_DIR" in installer


def test_shell_installer_does_not_embed_or_persist_github_access_tokens():
    installer = INSTALLER.read_text(encoding="utf-8")

    assert "access_token" not in installer
    assert "gho_" not in installer
    assert "ghu_" not in installer
    assert '"$CLI" auth' not in installer



def test_linux_installer_never_creates_automatic_startup_tasks_or_services():
    installer = INSTALLER.read_text(encoding="utf-8")

    # Remove legacy files from older releases, but never create/enable them.
    assert "remove_legacy_linux_startup()" in installer
    assert 'systemctl --user disable --now discord-api-trace.service' in installer
    assert 'rm -f -- "$unit_file"' in installer
    assert 'rm -f -- "$autostart_file"' in installer
    assert "systemctl --user enable discord-api-trace.service" not in installer
    assert "loginctl enable-linger" not in installer
    assert "Restart=on-failure" not in installer
    assert "RestartSec=5" not in installer
    assert "WantedBy=default.target" not in installer
    assert "X-GNOME-Autostart-enabled=true" not in installer
    assert 'cat > "$unit_file" <<UNIT' not in installer
    assert 'cat > "$autostart_dir/discord-api-trace.desktop" <<DESKTOP' not in installer
    assert 'nohup "$gui_path"' in installer  # One-time post-install launch only.

    # macOS retains its independent LaunchAgent implementation.
    assert "<key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>" in installer
    assert "<key>RunAtLoad</key><true/>" in installer
    assert "launchctl bootstrap" in installer
