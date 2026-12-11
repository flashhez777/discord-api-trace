#!/usr/bin/env bash
# Discord API Trace installer for Linux and macOS.
# Downloads the latest signed-by-release-checksum source archive, creates an
# isolated Python environment, and optionally opens a terminal running auth+watch.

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
  --no-launch           Install without opening a terminal running the monitor.
  --install-dir PATH    Installation directory (default: ~/.local/share/discord-api-trace).
  --bin-dir PATH        CLI symlink directory (default: ~/.local/bin).
  --self-test           Run local installer checks; no downloads or system changes.
  -h, --help            Show this help.

Optional GitHub onboarding:
  Set DISCORD_API_TRACE_GITHUB_CLIENT_ID before installation. The monitor
  terminal will run 'discord-api-trace auth' before starting 'watch'.
  Without a Client ID, the monitor starts directly.

You can also configure the Client ID later and run:
  discord-api-trace auth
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

write_monitor_launcher() {
    local cli_path="$1"
    local launcher="$2"

    {
        printf '#!/usr/bin/env bash\n'
        printf 'CLI=%q\n' "$cli_path"
        cat <<'WATCH'
set -u

pause_before_close() {
    if [[ -t 0 ]]; then
        printf '\nPress Enter to close this window...'
        read -r _ || true
    fi
}

if [[ -n "${DISCORD_API_TRACE_GITHUB_CLIENT_ID:-}" ]]; then
    printf '\nDiscord API Trace · GitHub authorization\n'
    printf 'Checking GitHub sign-in, repository star, and maintainer follow...\n'
    if ! "$CLI" auth; then
        printf '\nGitHub verification did not complete. Finish the actions shown above, then run:\n'
        printf '  discord-api-trace auth\n'
        printf '\nTo start monitoring without the onboarding check, run:\n'
        printf '  discord-api-trace watch\n'
        pause_before_close
        exit 1
    fi
fi

printf '\nDiscord API Trace · live monitor\n'
printf 'Press Ctrl+C to stop the live watch.\n\n'
"$CLI" watch
status=$?
if ((status != 0)); then
    printf '\nDiscord API Trace exited with code %s.\n' "$status"
fi
pause_before_close
exit "$status"
WATCH
    } > "$launcher"
    chmod 755 "$launcher"
}

launch_monitor_terminal() {
    local os_name="$1"
    local watch_script="$2"
    local mac_command="$3"
    local watch_command

    if ((NO_LAUNCH)); then
        log "Automatic monitor launch skipped (--no-launch)."
        return 0
    fi

    if [[ "$os_name" == "Darwin" ]]; then
        if command -v open >/dev/null 2>&1 && open -a Terminal "$mac_command" >/dev/null 2>&1; then
            log "Opened Terminal running GitHub onboarding (when configured) and discord-api-trace watch."
            return 0
        fi
        log "Could not open macOS Terminal automatically."
        return 1
    fi

    if [[ -z "${DISPLAY:-}" && -z "${WAYLAND_DISPLAY:-}" ]]; then
        log "No graphical terminal session detected; skipping automatic monitor launch."
        return 1
    fi

    if command -v x-terminal-emulator >/dev/null 2>&1; then
        x-terminal-emulator -e bash "$watch_script" >/dev/null 2>&1 &
    elif command -v gnome-terminal >/dev/null 2>&1; then
        gnome-terminal -- bash "$watch_script" >/dev/null 2>&1 &
    elif command -v konsole >/dev/null 2>&1; then
        konsole -e bash "$watch_script" >/dev/null 2>&1 &
    elif command -v mate-terminal >/dev/null 2>&1; then
        mate-terminal -- bash "$watch_script" >/dev/null 2>&1 &
    elif command -v lxterminal >/dev/null 2>&1; then
        lxterminal -e bash "$watch_script" >/dev/null 2>&1 &
    elif command -v xfce4-terminal >/dev/null 2>&1; then
        printf -v watch_command 'bash %q' "$watch_script"
        xfce4-terminal --command="$watch_command" >/dev/null 2>&1 &
    elif command -v xterm >/dev/null 2>&1; then
        xterm -e bash "$watch_script" >/dev/null 2>&1 &
    elif command -v kitty >/dev/null 2>&1; then
        kitty bash "$watch_script" >/dev/null 2>&1 &
    elif command -v alacritty >/dev/null 2>&1; then
        alacritty -e bash "$watch_script" >/dev/null 2>&1 &
    elif command -v foot >/dev/null 2>&1; then
        foot bash "$watch_script" >/dev/null 2>&1 &
    else
        log "No supported terminal emulator was found; skipping automatic monitor launch."
        return 1
    fi

    log "Opened a terminal running GitHub onboarding (when configured) and discord-api-trace watch."
    return 0
}

install_application() {
    local os_name archive manifest expected_hash actual_hash
    local extract_root project_root python_command venv_dir cli_path command_path
    local watch_script mac_command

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
    "$venv_dir/bin/python" -m pip install --disable-pip-version-check --upgrade "$INSTALL_DIR"

    cli_path="$venv_dir/bin/discord-api-trace"
    [[ -x "$cli_path" ]] || die "The CLI executable was not created by pip."
    "$cli_path" --version >/dev/null || die "The installed CLI self-test failed."

    mkdir -p "$BIN_DIR"
    command_path="$BIN_DIR/discord-api-trace"
    if [[ -e "$command_path" && ! -L "$command_path" ]]; then
        die "Refusing to overwrite an existing non-symlink: $command_path"
    fi
    ln -sfn "$cli_path" "$command_path"

    watch_script="$INSTALL_DIR/discord-api-trace-watch.sh"
    mac_command="$INSTALL_DIR/discord-api-trace-watch.command"
    write_monitor_launcher "$cli_path" "$watch_script"
    cp "$watch_script" "$mac_command"
    chmod 755 "$mac_command"

    if [[ -f "$INSTALL_DIR/VERSION" ]]; then
        APP_VERSION="$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")"
    fi
    log "Discord API Trace v${APP_VERSION} installed in: $INSTALL_DIR"
    log "CLI launcher: $command_path"
    case ":$PATH:" in
        *":$BIN_DIR:"*) ;;
        *) log "Add this directory to PATH if needed: $BIN_DIR" ;;
    esac
    log "To authenticate manually later, run: discord-api-trace auth"
    log "To monitor manually later, run: discord-api-trace watch"

    if ! launch_monitor_terminal "$os_name" "$watch_script" "$mac_command"; then
        log "Installation completed; automatic terminal launch was unavailable."
    fi
}

parse_arguments "$@"

if ((SELF_TEST)); then
    run_self_tests
    exit 0
fi

[[ -n "${HOME:-}" ]] || die "HOME is not set; run this installer as a regular user."
install_application
