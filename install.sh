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
LOG_PATH=""

cleanup_temp_root() {
    if [[ -n "${TEMP_ROOT:-}" && -d "$TEMP_ROOT" ]]; then
        rm -rf "$TEMP_ROOT"
    fi
}
# Exit and error handlers are installed after the logging helpers are defined.

INSTALL_DIR="${DISCORD_API_TRACE_INSTALL_DIR:-${HOME:-}/.local/share/discord-api-trace}"
BIN_DIR="${DISCORD_API_TRACE_BIN_DIR:-${HOME:-}/.local/bin}"
NO_LAUNCH=0
NO_PAUSE=0
SELF_TEST=0
ERROR_REPORTED=0
LAST_PYTHON_VERSION=""

log() {
    local message="$*"
    printf '[discord-api-trace] %s\n' "$message"
    if [[ -n "${LOG_PATH:-}" ]]; then
        printf '%s [INFO] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$message" >> "$LOG_PATH" 2>/dev/null || LOG_PATH=""
    fi
}

die() {
    local message="$*"
    ERROR_REPORTED=1
    printf '[discord-api-trace] ERROR: %s\n' "$message" >&2
    if [[ -n "${LOG_PATH:-}" ]]; then
        printf '%s [ERROR] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$message" >> "$LOG_PATH" 2>/dev/null || LOG_PATH=""
    fi
    exit 1
}

init_installer_log() {
    local state_home="${XDG_STATE_HOME:-$HOME/.local/state}"
    local log_dir="$state_home/discord-api-trace/logs"
    mkdir -p "$log_dir" 2>/dev/null || return 0
    LOG_PATH="$log_dir/installer-$(date -u '+%Y%m%d-%H%M%S').log"
    : > "$LOG_PATH" 2>/dev/null || LOG_PATH=""
}

on_error() {
    local status="$1" command_text="$2" line_number="$3"
    if ((ERROR_REPORTED == 0)); then
        ERROR_REPORTED=1
        printf '[discord-api-trace] ERROR: command failed at line %s (exit %s): %s\n' "$line_number" "$status" "$command_text" >&2
        if [[ -n "${LOG_PATH:-}" ]]; then
            printf '%s [ERROR] line=%s exit=%s command=%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$line_number" "$status" "$command_text" >> "$LOG_PATH" 2>/dev/null || LOG_PATH=""
        fi
    fi
    return 0
}

on_exit() {
    local status=$?
    trap - EXIT ERR
    cleanup_temp_root
    if ((status != 0)); then
        printf '\n[discord-api-trace] Installer failed (exit %s).\n' "$status" >&2
        if [[ -n "${LOG_PATH:-}" ]]; then
            printf '[discord-api-trace] Diagnostic log: %s\n' "$LOG_PATH" >&2
        else
            printf '[discord-api-trace] Could not create a persistent installer log.\n' >&2
        fi
        if ((NO_PAUSE == 0)) && [[ -t 0 && -t 1 && -r /dev/tty && -w /dev/tty ]]; then
            read -r -p '[discord-api-trace] Press Enter to close this terminal...' _ </dev/tty || true
            printf '\n' >/dev/tty 2>/dev/null || true
        fi
    fi
    exit "$status"
}
usage() {
    cat <<'USAGE'
Discord API Trace installer (Linux / macOS)

Usage:
  bash install.sh [options]

Options:
  --no-launch           Install without automatically opening the dashboard.
  --no-pause            Do not wait for Enter if installation fails.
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
    [[ "$actual" == "$expected" ]] || die "SHA-256 helper self-test failed."
    printf '%s  %s\n%s *%s\n' "$expected" "discord-api-trace.zip" "$expected" "discord-api-trace.zip" > "$temp_dir/SHA256SUMS"
    parsed="$(expected_sha256 "$temp_dir/SHA256SUMS" "discord-api-trace.zip")" \
        || die "Checksum manifest parser self-test failed."
    [[ "$parsed" == "$expected" ]] || die "Checksum manifest parser returned the wrong hash."
    printf '%064d  %s\n' 0 "discord-api-trace.zip" >> "$temp_dir/SHA256SUMS"
    if expected_sha256 "$temp_dir/SHA256SUMS" "discord-api-trace.zip" >/dev/null 2>&1; then
        die "Conflicting checksum entries were not rejected."
    fi
    [[ "$(xml_escape 'A&B<test>')" == 'A&amp;B&lt;test&gt;' ]] || die "XML escaping self-test failed."
    [[ "$(systemd_quote '/tmp/100% test')" == '"/tmp/100%% test"' ]] || die "systemd path escaping self-test failed."
    [[ "$(absolute_path "/")" == "/" ]] || die "Filesystem root normalization self-test failed."
    [[ "$RELEASE_BASE" == "https://github.com/flashhez777/discord-api-trace/releases/latest/download" ]] \
        || die "Release URL self-test failed."
    case "$(uname -s 2>/dev/null || printf 'unknown')" in
        MINGW*|MSYS*|CYGWIN*)
            # install.sh is for Linux/macOS. CI runs its self-test under Git Bash
            # on Windows too, but a POSIX /tmp venv is not a Windows venv test.
            log "Skipped POSIX Python venv smoke test under a Windows compatibility shell; use install.ps1 for Windows."
            ;;
        *)
            local python_command
            python_command="$(find_python)" || die "Python venv smoke test failed."
            log "Python virtual-environment smoke test passed using $python_command."
            ;;
    esac
    rm -rf "$temp_dir"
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
            --no-pause)
                NO_PAUSE=1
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
    local path="$1" parent name
    case "$path" in /*) ;; *) path="$PWD/$path" ;; esac
    if [[ "$path" == "/" ]]; then printf '/\n'; return 0; fi
    if [[ -d "$path" ]]; then (cd -P "$path" && pwd -P); return $?; fi
    path="${path%/}"
    name="$(basename "$path")"
    parent="$(dirname "$path")"
    [[ "$name" != "." && "$name" != ".." && -n "$name" ]] || return 1
    mkdir -p "$parent" || return 1
    parent="$(cd -P "$parent" && pwd -P)" || return 1
    printf '%s/%s\n' "$parent" "$name"
}

validate_install_paths() {
    [[ "$INSTALL_DIR" != "/" && "$BIN_DIR" != "/" ]] || die "Filesystem root cannot be used as an install or binary directory."
    [[ "$INSTALL_DIR" != "$HOME" ]] || die "The install directory cannot be HOME itself."
    [[ "$BIN_DIR" != "$INSTALL_DIR" ]] || die "The CLI bin directory must be separate from the application install directory."
    case "$BIN_DIR/" in "$INSTALL_DIR/"*) die "The CLI bin directory cannot be inside the application install directory." ;; esac
    case "$INSTALL_DIR/" in "$BIN_DIR/"*) die "The application install directory cannot be inside the CLI bin directory." ;; esac
    if [[ -e "$INSTALL_DIR" && ! -d "$INSTALL_DIR" ]]; then die "The install path exists but is not a directory: $INSTALL_DIR"; fi
    if [[ -d "$INSTALL_DIR" && ! -f "$INSTALL_DIR/pyproject.toml" ]]; then
        local entry
        for entry in "$INSTALL_DIR"/* "$INSTALL_DIR"/.[!.]* "$INSTALL_DIR"/..?*; do
            if [[ -e "$entry" || -L "$entry" ]]; then die "Refusing to overwrite an unrelated non-empty directory: $INSTALL_DIR"; fi
        done
    fi
    if [[ -e "$BIN_DIR" && ! -d "$BIN_DIR" ]]; then die "The CLI bin path exists but is not a directory: $BIN_DIR"; fi
    mkdir -p "$BIN_DIR" || die "Could not create the CLI bin directory: $BIN_DIR"
    [[ -w "$BIN_DIR" ]] || die "The CLI bin directory is not writable: $BIN_DIR"
    [[ -w "$(dirname "$INSTALL_DIR")" ]] || die "The install parent directory is not writable: $(dirname "$INSTALL_DIR")"
}

expected_sha256() {
    local manifest="$1" filename="$2"
    awk -v file="$filename" '
        NF >= 2 {
            name = $2
            sub(/^\*/, "", name)
            if (name != file) next
            hash = tolower($1)
            if (length(hash) != 64 || hash ~ /[^0-9a-f]/) { invalid = 1; next }
            if (count > 0 && hash != found) conflict = 1
            found = hash; count++
        }
        END {
            if (invalid) exit 2
            if (count == 0) exit 1
            if (conflict) exit 3
            print found
        }
    ' "$manifest"
}

validate_archive_entries() {
    local archive="$1"
    local python_command="$2"
    "$python_command" - "$archive" <<'PY'
import stat
import sys
import zipfile

archive_path = sys.argv[1]
seen = set()
found_project = False

try:
    with zipfile.ZipFile(archive_path) as archive:
        for entry in archive.infolist():
            name = entry.filename.replace("\\", "/")
            normalized = name.rstrip("/")
            parts = normalized.split("/")
            if (
                not normalized
                or name.startswith("/")
                or ":" in normalized
                or parts[0] != "discord-api-trace"
                or any(part in ("", ".", "..") for part in parts)
            ):
                raise ValueError(f"unsafe archive path: {entry.filename!r}")

            key = normalized.casefold()
            if key in seen:
                raise ValueError(f"duplicate archive path: {entry.filename!r}")
            seen.add(key)

            mode = (entry.external_attr >> 16) & 0xFFFF
            kind = stat.S_IFMT(mode)
            if stat.S_ISLNK(mode) or kind not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise ValueError(f"unsupported special archive entry: {entry.filename!r}")
            if entry.flag_bits & 0x1:
                raise ValueError(f"encrypted archive entry is not supported: {entry.filename!r}")

            if normalized == "discord-api-trace/pyproject.toml":
                found_project = True

    if not found_project:
        raise ValueError("archive is missing discord-api-trace/pyproject.toml")
except (OSError, ValueError, zipfile.BadZipFile) as exc:
    print(f"ZIP validation failed: {exc}", file=sys.stderr)
    raise SystemExit(1)
PY
}

systemd_quote() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    value="${value//%/%%}"
    value="${value//\$/\$\$}"
    printf '"%s"' "$value"
}

xml_escape() {
    printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g' -e 's/"/\&quot;/g' -e "s/'/\&apos;/g"
}

shell_quote() {
    local value="$1"
    value="${value//\'/\'\\\'\'}"
    printf "'%s'" "$value"
}

desktop_exec_quote() {
    local value="$1"
    value="${value//%/%%}"
    value="${value//\\/\\\\}"
    value="${value//\"/\\\"}"
    printf '"%s"' "$value"
}

desktop_field_escape() {
    local value="$1"
    value="${value//\\/\\\\}"
    value="${value// /\\s}"
    printf '%s' "$value"
}

download_file() {
    local url="$1"
    local destination="$2"

    if command -v curl >/dev/null 2>&1; then
        curl --fail --location --silent --show-error \
            --retry 4 --retry-connrefused --connect-timeout 15 --max-time 300 \
            --output "$destination" "$url"
    elif command -v wget >/dev/null 2>&1; then
        wget --quiet --tries=4 --waitretry=2 --timeout=30 --read-timeout=30 --output-document="$destination" "$url"
    else
        die "Install curl or wget, then run this installer again."
    fi
    [[ -s "$destination" ]] || die "The download from $url completed with an empty file."
}

probe_python_venv() {
    local python_command="$1" probe_dir probe_python
    probe_dir="$(mktemp -d "${TMPDIR:-/tmp}/discord-api-trace-python-probe.XXXXXX")" || return 1
    probe_python="$probe_dir/bin/python"
    if "$python_command" -m venv "$probe_dir" >> "${LOG_PATH:-/dev/null}" 2>&1 && [[ -x "$probe_python" ]] &&
        "$probe_python" -m pip --version >/dev/null 2>&1; then
        rm -rf "$probe_dir"
        return 0
    fi
    printf '[discord-api-trace] Python candidate failed the virtual-environment smoke test: %s\n' "$python_command" >&2
    if [[ -n "${LOG_PATH:-}" ]]; then tail -n 12 "$LOG_PATH" >&2 || true; fi
    rm -rf "$probe_dir"
    return 1
}

run_logged() {
    local description="$1"
    shift
    local -a pipeline_status
    local command_status output_tail
    log "$description"
    if "$@" 2>&1 | tee -a "${LOG_PATH:-/dev/null}"; then
        return 0
    else
        pipeline_status=("${PIPESTATUS[@]}")
        command_status="${pipeline_status[0]:-1}"
        output_tail=""
        if [[ -n "${LOG_PATH:-}" ]]; then output_tail="$(tail -n 18 "$LOG_PATH" 2>/dev/null || true)"; fi
        die "$description failed (exit code $command_status). Last output: ${output_tail:-unavailable}. Check the installer log: ${LOG_PATH:-unavailable}."
    fi
}

run_optional_logged() {
    local description="$1"
    shift
    local -a pipeline_status
    local command_status
    if "$@" 2>&1 | tee -a "${LOG_PATH:-/dev/null}"; then
        log "$description completed."
        return 0
    else
        pipeline_status=("${PIPESTATUS[@]}")
        command_status="${pipeline_status[0]:-1}"
        log "WARNING: $description failed (exit code $command_status); core monitoring remains available."
        if [[ -n "${LOG_PATH:-}" ]]; then tail -n 12 "$LOG_PATH" >&2 || true; fi
        return 1
    fi
}
find_python() {
    local candidate resolved version
    for candidate in python3.12 python3.11 python3 python; do
        resolved="$(command -v "$candidate" 2>/dev/null || true)"
        [[ -n "$resolved" ]] || continue
        version="$("$resolved" -c 'import sys, venv, ensurepip; print("%d.%d.%d" % sys.version_info[:3]); raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null)" || continue
        LAST_PYTHON_VERSION="$version"
        if probe_python_venv "$resolved"; then
            printf '%s\n' "$resolved"
            return 0
        fi
        printf '[discord-api-trace] Skipping Python %s at %s: venv smoke test failed.\n' "$version" "$resolved" >&2
    done
    if [[ "$(uname -s 2>/dev/null || true)" == "Linux" ]] && command -v apt-get >/dev/null 2>&1; then
        local versioned_package=""
        if [[ -n "$LAST_PYTHON_VERSION" ]]; then versioned_package="python${LAST_PYTHON_VERSION%.*}-venv"; fi
        die "No Python 3.11+ runtime passed the virtual-environment and pip smoke test. On Ubuntu/Debian, install the matching venv package and retry: sudo apt-get update && sudo apt-get install python3-venv ${versioned_package}. See the installer log: ${LOG_PATH:-unavailable}."
    fi
    die "No Python 3.11+ runtime passed the virtual-environment and pip smoke test. Install the standard Python 3.12 distribution from python.org or Homebrew, then rerun the installer. See log: ${LOG_PATH:-unavailable}."
}

create_desktop_shortcut() {
    local os_name="$1"
    local gui_path="$2"
    local icon_path="$3"

    if [[ "$os_name" == "Darwin" ]]; then
        local app_bundle="$HOME/Applications/Discord API Trace.app"
        mkdir -p "$app_bundle/Contents/MacOS" "$app_bundle/Contents/Resources"
        cp "$icon_path" "$app_bundle/Contents/Resources/discord-api-trace.svg"
        cat > "$app_bundle/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Discord API Trace</string>
  <key>CFBundleDisplayName</key><string>Discord API Trace</string>
  <key>CFBundleIdentifier</key><string>com.flashhez777.discord-api-trace</string>
  <key>CFBundleVersion</key><string>$(xml_escape "$APP_VERSION")</string>
  <key>CFBundleShortVersionString</key><string>$(xml_escape "$APP_VERSION")</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>DiscordAPITrace</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST
        cat > "$app_bundle/Contents/MacOS/DiscordAPITrace" <<LAUNCH
#!/bin/sh
exec $(shell_quote "$gui_path") "\$@"
LAUNCH
        chmod 755 "$app_bundle/Contents/MacOS/DiscordAPITrace"
        log "Created macOS app launcher: $app_bundle"
        return 0
    fi

    local applications="$HOME/.local/share/applications"
    mkdir -p "$applications"
    local desktop_exec desktop_icon
    desktop_exec="$(desktop_exec_quote "$gui_path")"
    desktop_icon="$(desktop_field_escape "$icon_path")"
    cat > "$applications/discord-api-trace.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Discord API Trace
Comment=Discord service health and cross-platform network diagnostics
Exec=$desktop_exec
Icon=$desktop_icon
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
WorkingDirectory=$(systemd_quote "$INSTALL_DIR")
ExecStart=$(systemd_quote "$gui_path")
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
                    if loginctl enable-linger "${USER:-$(id -un)}" >/dev/null 2>&1; then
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
  <array><string>$(xml_escape "$gui_path")</string></array>
  <key>WorkingDirectory</key><string>$(xml_escape "$INSTALL_DIR")</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$(xml_escape "$INSTALL_DIR/logs/agent-stdout.log")</string>
  <key>StandardErrorPath</key><string>$(xml_escape "$INSTALL_DIR/logs/agent-stderr.log")</string>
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

stop_existing_service() {
    local os_name="$1"
    if [[ "$os_name" == "Linux" ]]; then
        if command -v systemctl >/dev/null 2>&1 && systemctl --user is-active --quiet discord-api-trace.service; then
            systemctl --user stop discord-api-trace.service \
                || die "Could not stop the running Discord API Trace service before updating."
        fi
    elif [[ "$os_name" == "Darwin" ]] && command -v launchctl >/dev/null 2>&1; then
        launchctl bootout "gui/$(id -u)" "$HOME/Library/LaunchAgents/com.flashhez777.discord-api-trace.plist" >/dev/null 2>&1 || true
    fi
}

install_application() {
    local os_name archive manifest expected_hash actual_hash
    local extract_root project_root python_command venv_dir cli_path command_path gui_link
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

    INSTALL_DIR="$(absolute_path "$INSTALL_DIR")" || die "Could not resolve install directory."
    BIN_DIR="$(absolute_path "$BIN_DIR")" || die "Could not resolve CLI bin directory."
    validate_install_paths
    python_command="$(find_python)"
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

    expected_hash="$(expected_sha256 "$manifest" "discord-api-trace.zip")"
    [[ "$expected_hash" =~ ^[[:xdigit:]]{64}$ ]] \
        || die "The release manifest is missing the archive checksum or contains invalid/conflicting checksums."
    actual_hash="$(sha256_file "$archive")" \
        || die "Could not calculate the downloaded archive checksum."
    if [[ "$actual_hash" != "$expected_hash" ]]; then
        die "SHA-256 verification failed. The downloaded archive does not match the release manifest."
    fi
    log "Release archive SHA-256 verified."

    unzip -tq "$archive" >/dev/null || die "The release ZIP failed its integrity check."
    validate_archive_entries "$archive" "$python_command" || die "The release ZIP contains an unexpected root, unsafe path, duplicate path, symlink, special file, or missing project metadata."
    mkdir -p "$extract_root"
    unzip -q "$archive" -d "$extract_root"
    project_root="$extract_root/discord-api-trace"
    [[ -f "$project_root/pyproject.toml" && -f "$project_root/VERSION" ]] \
        || die "The release archive does not contain the expected project metadata."

    APP_VERSION="$(tr -d '[:space:]' < "$project_root/VERSION")"
    [[ "$APP_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([+-][0-9A-Za-z.-]+)?$ ]] \
        || die "The release archive contains an invalid VERSION value: $APP_VERSION"

    stop_existing_service "$os_name"
    mkdir -p "$INSTALL_DIR"
    if [[ -e "$INSTALL_DIR/discord_api_trace" || -L "$INSTALL_DIR/discord_api_trace" ]]; then
        [[ -d "$INSTALL_DIR/discord_api_trace" && ! -L "$INSTALL_DIR/discord_api_trace" ]] \
            || die "Refusing to replace a package path that is not a normal directory: $INSTALL_DIR/discord_api_trace"
        log "Replacing the previous Discord API Trace package tree and removing stale Python modules."
        rm -rf "$INSTALL_DIR/discord_api_trace"
    fi
    if [[ -f "$INSTALL_DIR/VERSION" ]]; then
        previous_version="$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")"
        if [[ "$previous_version" != "$APP_VERSION" ]]; then
            log "Updating existing installation from $previous_version to $APP_VERSION."
        fi
    fi
    cp -R "$project_root/." "$INSTALL_DIR/"

    venv_dir="$INSTALL_DIR/.venv"
    log "Creating the isolated Python environment."
    run_logged "Creating and bootstrapping the isolated Python environment at $venv_dir." "$python_command" -m venv --clear "$venv_dir"
    [[ -x "$venv_dir/bin/python" ]] || die "Python returned success but did not create $venv_dir/bin/python. Check permissions, antivirus and free disk space."
    run_logged "Verifying the new virtual environment." "$venv_dir/bin/python" -c 'import sys, venv, ensurepip; assert sys.prefix != sys.base_prefix; print("Virtual environment:", sys.executable)'
    run_logged "Upgrading pip in the isolated environment." "$venv_dir/bin/python" -m pip install --disable-pip-version-check --retries 5 --timeout 30 --upgrade pip
    run_logged "Installing the core Discord API Trace package." "$venv_dir/bin/python" -m pip install --disable-pip-version-check --retries 5 --timeout 30 --upgrade "$INSTALL_DIR"
    if ! run_optional_logged "Optional HTTP / SOCKS proxy support installation" "$venv_dir/bin/python" -m pip install --disable-pip-version-check --retries 5 --timeout 30 --upgrade "$INSTALL_DIR[proxy]"; then
        log "SOCKS proxy dependencies could not be installed; HTTP proxy support remains available."
    fi
    if ! run_optional_logged "Optional QUIC / HTTP/3 dependency installation" "$venv_dir/bin/python" -m pip install --disable-pip-version-check --retries 5 --timeout 30 --upgrade "$INSTALL_DIR[quic]"; then
        log "QUIC probes will be marked unavailable; the core monitor and dashboard are installed."
    fi
    run_logged "Checking installed Python dependencies." "$venv_dir/bin/python" -m pip check
    run_logged "Verifying the imported package version." "$venv_dir/bin/python" -c 'import sys, discord_api_trace; actual=discord_api_trace.__version__; print("Installed package version:", actual); raise SystemExit(0 if actual == sys.argv[1] else 1)' "$APP_VERSION"

    cli_path="$venv_dir/bin/discord-api-trace"
    [[ -x "$cli_path" ]] || die "The CLI executable was not created by pip."
    run_logged "Verifying the installed CLI." "$cli_path" --version

    gui_path="$venv_dir/bin/discord-api-trace-gui"
    [[ -x "$gui_path" ]] || die "The cross-platform dashboard launcher was not created by pip."
    run_logged "Verifying packaged dashboard assets." "$venv_dir/bin/python" -c 'from pathlib import Path; import discord_api_trace.gui as gui; assert (Path(gui.__file__).parent / "web" / "index.html").is_file()'

    mkdir -p "$BIN_DIR"
    command_path="$BIN_DIR/discord-api-trace"
    gui_link="$BIN_DIR/discord-api-trace-gui"
    if [[ -e "$command_path" && ! -L "$command_path" ]]; then
        die "Refusing to overwrite an existing non-symlink: $command_path"
    fi
    if [[ -e "$gui_link" && ! -L "$gui_link" ]]; then
        die "Refusing to overwrite an existing non-symlink: $gui_link"
    fi
    local cli_tmp="$command_path.tmp.$$" gui_tmp="$gui_link.tmp.$$"
    rm -f "$cli_tmp" "$gui_tmp"
    ln -s "$cli_path" "$cli_tmp" && mv -f "$cli_tmp" "$command_path" \
        || die "Could not create CLI launcher symlink: $command_path"
    ln -s "$gui_path" "$gui_tmp" && mv -f "$gui_tmp" "$gui_link" \
        || die "Could not create dashboard launcher symlink: $gui_link"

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

[[ -n "${HOME:-}" ]] || die "HOME is not set; run this installer as a regular user."
init_installer_log
trap 'on_error "$?" "$BASH_COMMAND" "${BASH_LINENO[0]:-$LINENO}"' ERR
trap on_exit EXIT
log "Installer log: ${LOG_PATH:-unavailable (log directory is not writable)}"

parse_arguments "$@"

if ((SELF_TEST)); then
    run_self_tests
    exit 0
fi

install_application
