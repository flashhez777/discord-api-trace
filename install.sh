#!/usr/bin/env bash
# Discord API Trace installer for Linux and macOS.
# Downloads the latest signed-by-release-checksum source archive, creates an
# isolated Python environment, and optionally opens the cross-platform dashboard.

set -Eeuo pipefail

REPOSITORY="flashhez777/discord-api-trace"
RELEASE_BASE="https://github.com/${REPOSITORY}/releases/latest/download"
ARCHIVE_URL="${RELEASE_BASE}/discord-api-trace.zip"
CHECKSUM_URL="${RELEASE_BASE}/SHA256SUMS"
APP_VERSION="latest"
TEMP_ROOT=""

cleanup_temp_root() {
    if [[ -n "${TEMP_ROOT:-}" && -d "$TEMP_ROOT" ]]; then
        rm -rf "$TEMP_ROOT"
    fi
}
trap cleanup_temp_root EXIT

INSTALL_DIR="${DISCORD_API_TRACE_INSTALL_DIR:-${HOME:-}/.local/share/discord-api-trace}"
BIN_DIR="${DISCORD_API_TRACE_BIN_DIR:-${HOME:-}/.local/bin}"
NO_LAUNCH=0
SELF_TEST=0

log() {
    printf '[discord-api-trace] %s\n' "$*"
}

die() {
    printf '[discord-api-trace] ERROR: %s\n' "$*" >&2
    exit 1
}

usage() {
    cat <<'USAGE'
Discord API Trace installer (Linux / macOS)

Usage:
  bash install.sh [options]

Options:
  --no-launch           Install without automatically opening the dashboard.
  --install-dir PATH    Installation directory (default: ~/.local/share/discord-api-trace).
  --bin-dir PATH        CLI symlink directory (default: ~/.local/bin).
  --self-test           Run local installer checks; no downloads or system changes.
  -h, --help            Show this help.

The installer creates a desktop launcher and opens the same responsive dashboard.
  The CLI remains optional for automation and headless workflows.

USAGE
}

sha256_file() {
    local file="$1"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$file" | awk '{print tolower($1)}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$file" | awk '{print tolower($1)}'
    else
        return 127
    fi
}

run_self_tests() {
    local temp_dir actual expected
    temp_dir="$(mktemp -d "${TMPDIR:-/tmp}/discord-api-trace-self-test.XXXXXX")" \
        || die "Could not create a temporary self-test directory."
    printf 'abc' > "$temp_dir/checksum-input.txt"
    expected="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    actual="$(sha256_file "$temp_dir/checksum-input.txt")" \
        || die "No supported SHA-256 utility is available."
    rm -rf "$temp_dir"

    [[ "$actual" == "$expected" ]] || die "SHA-256 helper self-test failed."
    [[ "$RELEASE_BASE" == "https://github.com/flashhez777/discord-api-trace/releases/latest/download" ]] \
        || die "Release URL self-test failed."
    log "self-test passed (no downloads or system changes)."
}

parse_arguments() {
    while (($#)); do
        case "$1" in
            --no-launch)
                NO_LAUNCH=1
                shift
                ;;
            --self-test)
                SELF_TEST=1
                shift
                ;;
            --install-dir)
                (($# >= 2)) || die "--install-dir requires a path."
                INSTALL_DIR="$2"
                shift 2
                ;;
            --bin-dir)
                (($# >= 2)) || die "--bin-dir requires a path."
                BIN_DIR="$2"
                shift 2
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            *)
                die "Unknown option: $1 (use --help for usage)."
                ;;
        esac
    done
}

absolute_path() {
    local path="$1"
    case "$path" in
        /*) printf '%s\n' "$path" ;;
        *) printf '%s/%s\n' "$PWD" "$path" ;;
    esac
}

download_file() {
    local url="$1"
    local destination="$2"

    if command -v curl >/dev/null 2>&1; then
        curl --fail --location --silent --show-error \
            --retry 3 --connect-timeout 15 --max-time 300 \
            --output "$destination" "$url"
    elif command -v wget >/dev/null 2>&1; then
        wget --quiet --tries=3 --timeout=30 --output-document="$destination" "$url"
    else
        die "Install curl or wget, then run this installer again."
    fi
}

find_python() {
    local candidate
    for candidate in python3.12 python3.11 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 && \
            "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' \
                >/dev/null 2>&1; then
            command -v "$candidate"
            return 0
        fi
    done
    die "Python 3.11 or newer is required. Install Python and run this installer again."
}

create_desktop_shortcut() {
    local os_name="$1"
    local gui_path="$2"
    local icon_path="$3"

    if [[ "$os_name" == "Darwin" ]]; then
        local app_bundle="$HOME/Applications/Discord API Trace.app"
        mkdir -p "$app_bundle/Contents/MacOS" "$app_bundle/Contents/Resources"
        cp "$icon_path" "$app_bundle/Contents/Resources/discord-api-trace.svg"
        cat > "$app_bundle/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Discord API Trace</string>
  <key>CFBundleDisplayName</key><string>Discord API Trace</string>
  <key>CFBundleIdentifier</key><string>com.flashhez777.discord-api-trace</string>
  <key>CFBundleVersion</key><string>0.11.1</string>
  <key>CFBundleShortVersionString</key><string>0.11.1</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>DiscordAPITrace</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST
        cat > "$app_bundle/Contents/MacOS/DiscordAPITrace" <<LAUNCH
#!/bin/sh
exec "$gui_path"
LAUNCH
        chmod 755 "$app_bundle/Contents/MacOS/DiscordAPITrace"
        log "Created macOS app launcher: $app_bundle"
        return 0
    fi

    local applications="$HOME/.local/share/applications"
    mkdir -p "$applications"
    cat > "$applications/discord-api-trace.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Discord API Trace
Comment=Discord service health and cross-platform network diagnostics
Exec="$gui_path"
Icon=$icon_path
Terminal=false
Categories=Network;Utility;Development;
StartupNotify=true
DESKTOP
    chmod 644 "$applications/discord-api-trace.desktop"
    log "Created Linux application launcher: $applications/discord-api-trace.desktop"
}


install_persistent_service() {
    local os_name="$1" gui_path="$2"
    SERVICE_KIND="none"

    if [[ "$os_name" == "Linux" ]]; then
        local unit_dir="$HOME/.config/systemd/user"
        local unit_file="$unit_dir/discord-api-trace.service"
        mkdir -p "$unit_dir" "$INSTALL_DIR/logs"
        cat > "$unit_file" <<UNIT
[Unit]
Description=Discord API Trace local dashboard and telemetry monitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory="$INSTALL_DIR"
ExecStart="$gui_path"
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
UNIT
        if command -v systemctl >/dev/null 2>&1 && systemctl --user daemon-reload >/dev/null 2>&1; then
            if systemctl --user enable discord-api-trace.service >/dev/null 2>&1; then
                SERVICE_KIND="systemd"
                log "Enabled persistent systemd user service with automatic crash restart."
                if command -v loginctl >/dev/null 2>&1; then
                    if loginctl enable-linger "$USER" >/dev/null 2>&1; then
                        log "Enabled user lingering so the user service can continue after logout."
                    else
                        log "User lingering could not be enabled without additional permissions; service lifetime may follow the login session."
                    fi
                fi
                return 0
            fi
        fi
        log "systemd user services are unavailable; installing desktop-session autostart fallback."
        local autostart_dir="$HOME/.config/autostart"
        mkdir -p "$autostart_dir"
        cat > "$autostart_dir/discord-api-trace.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Discord API Trace
Comment=Start the Discord API Trace local dashboard and telemetry monitor
Exec="$gui_path"
Terminal=false
X-GNOME-Autostart-enabled=true
DESKTOP
        SERVICE_KIND="desktop"
        return 0
    fi

    if [[ "$os_name" == "Darwin" ]]; then
        local launch_dir="$HOME/Library/LaunchAgents"
        local plist="$launch_dir/com.flashhez777.discord-api-trace.plist"
        mkdir -p "$launch_dir" "$INSTALL_DIR/logs"
        cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.flashhez777.discord-api-trace</string>
  <key>ProgramArguments</key>
  <array><string>$gui_path</string></array>
  <key>WorkingDirectory</key><string>$INSTALL_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$INSTALL_DIR/logs/agent-stdout.log</string>
  <key>StandardErrorPath</key><string>$INSTALL_DIR/logs/agent-stderr.log</string>
</dict>
</plist>
PLIST
        SERVICE_KIND="launchagent"
        log "Installed persistent macOS LaunchAgent with KeepAlive and RunAtLoad."
        return 0
    fi
    return 1
}

launch_desktop_dashboard() {
    local os_name="$1"
    local gui_path="$2"

    if ((NO_LAUNCH)); then
        log "Immediate dashboard launch skipped (--no-launch); login startup remains configured."
        return 0
    fi

    if [[ "$SERVICE_KIND" == "systemd" ]]; then
        systemctl --user import-environment DISPLAY WAYLAND_DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS >/dev/null 2>&1 || true
        if systemctl --user start discord-api-trace.service >/dev/null 2>&1; then
            log "Started persistent local dashboard service (restart-on-failure enabled)."
            return 0
        fi
        log "systemd user service could not be started; trying direct background launch."
    elif [[ "$SERVICE_KIND" == "launchagent" ]]; then
        if launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.flashhez777.discord-api-trace.plist" >/dev/null 2>&1; then
            log "Started persistent macOS dashboard LaunchAgent."
            return 0
        fi
        if launchctl kickstart -k "gui/$(id -u)/com.flashhez777.discord-api-trace" >/dev/null 2>&1; then
            log "Started persistent macOS dashboard LaunchAgent."
            return 0
        fi
        log "LaunchAgent activation failed; trying direct background launch."
    fi

    if [[ "$os_name" == "Linux" && -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
        log "No graphical session detected; the application is installed and can be opened from the desktop application menu."
        return 1
    fi

    if command -v nohup >/dev/null 2>&1; then
        nohup "$gui_path" >> "$INSTALL_DIR/dashboard.log" 2>&1 </dev/null &
        log "Started the Discord API Trace dashboard and local diagnostics agent."
        return 0
    fi

    log "Could not locate nohup; use the Discord API Trace desktop launcher."
    return 1
}

install_application() {
    local os_name archive manifest expected_hash actual_hash
    local extract_root project_root python_command venv_dir cli_path command_path
    local gui_path icon_path

    os_name="$(uname -s 2>/dev/null || printf 'unknown')"
    case "$os_name" in
        Linux|Darwin) ;;
        *) die "This installer supports Linux and macOS. Detected: $os_name." ;;
    esac

    command -v awk >/dev/null 2>&1 || die "The awk utility is required."
    command -v unzip >/dev/null 2>&1 || die "The unzip utility is required."
    command -v mktemp >/dev/null 2>&1 || die "The mktemp utility is required."

    if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
        die "Install curl or wget, then run this installer again."
    fi
    if ! command -v sha256sum >/dev/null 2>&1 && ! command -v shasum >/dev/null 2>&1; then
        die "A SHA-256 utility (sha256sum or shasum) is required."
    fi

    INSTALL_DIR="$(absolute_path "$INSTALL_DIR")"
    BIN_DIR="$(absolute_path "$BIN_DIR")"
    TEMP_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/discord-api-trace-install.XXXXXX")" \
        || die "Could not create a temporary installation directory."

    archive="$TEMP_ROOT/discord-api-trace.zip"
    manifest="$TEMP_ROOT/SHA256SUMS"
    extract_root="$TEMP_ROOT/extracted"

    log "Downloading the latest Discord API Trace release."
    download_file "$ARCHIVE_URL" "$archive" \
        || die "Could not download the release archive."
    download_file "$CHECKSUM_URL" "$manifest" \
        || die "Could not download the release SHA-256 manifest."

    expected_hash="$(awk '$2 == "discord-api-trace.zip" { print tolower($1); exit }' "$manifest")"
    [[ "$expected_hash" =~ ^[[:xdigit:]]{64}$ ]] \
        || die "The release manifest does not contain a valid archive checksum."
    actual_hash="$(sha256_file "$archive")" \
        || die "Could not calculate the downloaded archive checksum."
    if [[ "$actual_hash" != "$expected_hash" ]]; then
        die "SHA-256 verification failed. The downloaded archive does not match the release manifest."
    fi
    log "Release archive SHA-256 verified."

    unzip -tq "$archive" >/dev/null || die "The release ZIP failed its integrity check."
    mkdir -p "$extract_root"
    unzip -q "$archive" -d "$extract_root"
    project_root="$extract_root/discord-api-trace"
    [[ -f "$project_root/pyproject.toml" ]] \
        || die "The release archive does not contain the expected project files."

    python_command="$(find_python)"
    mkdir -p "$INSTALL_DIR"
    cp -R "$project_root/." "$INSTALL_DIR/"

    venv_dir="$INSTALL_DIR/.venv"
    log "Creating the isolated Python environment."
    "$python_command" -m venv "$venv_dir" \
        || die "Could not create the Python virtual environment."
    "$venv_dir/bin/python" -m pip install --disable-pip-version-check --upgrade pip
    "$venv_dir/bin/python" -m pip install --disable-pip-version-check --upgrade "$INSTALL_DIR[quic]"

    cli_path="$venv_dir/bin/discord-api-trace"
    [[ -x "$cli_path" ]] || die "The CLI executable was not created by pip."
    "$cli_path" --version >/dev/null || die "The installed CLI self-test failed."

    gui_path="$venv_dir/bin/discord-api-trace-gui"
    [[ -x "$gui_path" ]] || die "The cross-platform dashboard launcher was not created by pip."
    "$venv_dir/bin/python" -c 'from pathlib import Path; import discord_api_trace.gui as gui; assert (Path(gui.__file__).parent / "web" / "index.html").is_file()' \
        || die "The cross-platform web dashboard assets are missing from the installed package."

    mkdir -p "$BIN_DIR"
    command_path="$BIN_DIR/discord-api-trace"
    if [[ -e "$command_path" && ! -L "$command_path" ]]; then
        die "Refusing to overwrite an existing non-symlink: $command_path"
    fi
    ln -sfn "$cli_path" "$command_path"
    ln -sfn "$gui_path" "$BIN_DIR/discord-api-trace-gui"

    icon_path="$INSTALL_DIR/discord_api_trace/web/icons/icon.svg"
    [[ -f "$icon_path" ]] || die "The dashboard app icon was not installed."
    create_desktop_shortcut "$os_name" "$gui_path" "$icon_path"
    install_persistent_service "$os_name" "$gui_path"         || log "Persistent startup registration is unavailable on this system."

    if [[ -f "$INSTALL_DIR/VERSION" ]]; then
        APP_VERSION="$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")"
    fi
    log "Discord API Trace v${APP_VERSION} installed in: $INSTALL_DIR"
    log "CLI launcher: $command_path"
    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) log "Add this directory to PATH if needed: $BIN_DIR" ;;
    esac
    log "GUI launcher: $gui_path"
    log "The responsive dashboard runs in a browser app window; no terminal is required."
    log "iPhone/iPad support is provided by the installable HTTPS PWA."
    if ! launch_desktop_dashboard "$os_name" "$gui_path"; then
        log "Installation completed; open Discord API Trace from the desktop application launcher."
    fi
}

parse_arguments "$@"

if ((SELF_TEST)); then
    run_self_tests
    exit 0
fi

[[ -n "${HOME:-}" ]] || die "HOME is not set; run this installer as a regular user."
install_application
