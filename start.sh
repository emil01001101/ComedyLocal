#!/bin/sh
# Starts ComedyLocal, or installs it as a service. See ./start.sh help.
# The first run prepares a private Python environment in .venv
# (this is the only step that needs the internet). Every command can be repeated safely.
set -e
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
SERVICE=comedylocal
UNIT=/etc/systemd/system/$SERVICE.service

usage() {
    cat <<'EOF'
./start.sh [options]                  run here, until Ctrl+C (options: ./start.sh --help)
./start.sh install-service [options]  run in the background, now and after every reboot
./start.sh uninstall-service          remove the service; settings and shows stay
./start.sh start | stop | restart     control the service
./start.sh status                     is it running?
./start.sh logs                       its messages (Ctrl+C to leave)
./start.sh app                        settings in a window, and an icon in the panel (needs a desktop)
./start.sh uninstall-app              remove both from the desktop
./start.sh setup                      only install what is missing (FFmpeg, Python packages)
EOF
}

fail() {
    echo "$*" >&2
    exit 1
}

as_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null; then
        sudo "$@"
    else
        fail "This needs the administrator: run it as root, or install sudo."
    fi
}

# "Raspberry Pi 5 Model B Rev 1.0" and so on; nothing on other computers.
raspberry_pi() {
    tr -d '\0' 2>/dev/null <"${PI_MODEL_FILE:-/proc/device-tree/model}" | grep -E '^Raspberry Pi (Compute Module )?[45]'
}

need_systemd() {
    command -v systemctl >/dev/null || fail "This computer does not use systemd, so there is no service."
}

need_service() {
    need_systemd
    systemctl cat "$SERVICE" >/dev/null 2>&1 || fail "The service is not installed. Install it with:  ./start.sh install-service"
}

# Installs the missing system packages, on systems with apt.
packages() {
    missing=
    if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then missing="ffmpeg"; fi
    if ! command -v "$PYTHON" >/dev/null; then missing="$missing python3 python3-venv"
    elif ! "$PYTHON" -c 'import ensurepip' 2>/dev/null; then missing="$missing python3-venv"; fi
    [ -n "$missing" ] || return 0
    command -v apt-get >/dev/null || fail "Install these with the package manager of your system: $missing"
    echo "Installing: $missing"
    as_root apt-get update
    # shellcheck disable=SC2086  # one word per package
    as_root apt-get install -y $missing
}

ready() {
    .venv/bin/python -c 'import fastapi, uvicorn, PIL' 2>/dev/null
}

prepare() {
    if ready; then return 0; fi
    if model=$(raspberry_pi 2>/dev/null); then
        echo "$model"
        packages
    fi
    if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        echo "ComedyLocal needs Python 3.11 or newer. Install it, or set PYTHON=/path/to/python3." >&2
        [ -z "$model" ] || echo "On a Raspberry Pi, that means Raspberry Pi OS 12 (Bookworm) or newer." >&2
        exit 1
    fi
    echo "Preparing the Python environment..."
    if ! "$PYTHON" -m venv .venv; then
        fail "On Debian and Ubuntu, this installs what is missing:  ./start.sh setup"
    fi
    .venv/bin/python -m pip install --quiet -r requirements.txt
}

install_service() {
    need_systemd
    # Files made by root in somebody's folder could not be changed by the service later.
    if [ "$(id -u)" -eq 0 ] && [ -n "$SUDO_USER" ] && [ "$(stat -c %u .)" -ne 0 ]; then
        fail "Run it without sudo:  ./start.sh install-service  (it asks for the password itself)"
    fi
    prepare
    exec .venv/bin/python -m comedylocal --autostart "$@"
}

uninstall_service() {
    need_service
    systemctl cat "$SERVICE" | grep -q "Written by ComedyLocal" ||
        fail "$UNIT was not written by ComedyLocal, so it is left as it is."
    as_root systemctl disable --now "$SERVICE"
    as_root rm -f "$UNIT"
    as_root systemctl daemon-reload
    echo "The service is removed. Settings, data and shows are untouched."
}

logs() {
    need_service
    follow=
    if [ -t 1 ]; then follow=-f; fi
    # Only some groups may read the messages of services.
    if id -nG | grep -qwE 'root|adm|systemd-journal|wheel'; then
        exec journalctl -u "$SERVICE" -n 100 $follow
    fi
    as_root journalctl -u "$SERVICE" -n 100 $follow
}

app_works() {
    .venv/bin/python -m comedylocal.desktop.linux check >/dev/null 2>&1
}

app() {
    [ -n "$DISPLAY$WAYLAND_DISPLAY" ] ||
        fail "The app needs a desktop. Without one, change config.toml, and then:  ./start.sh restart"
    [ "$(id -u)" -ne 0 ] || [ "$(stat -c %u .)" -eq 0 ] || fail "Run it without sudo:  ./start.sh app"
    packages                                       # also FFmpeg, for the service
    prepare
    if ! .venv/bin/python -c 'import PySide6.QtWidgets, tomlkit' 2>/dev/null; then
        echo "Preparing the app..."
        .venv/bin/python -m pip install --quiet -r requirements-app.txt ||
            fail "The app does not exist for this system. The channel and its web page work without it."
    fi
    if ! app_works && command -v apt-get >/dev/null; then
        echo "Installing the libraries for the window"
        as_root apt-get update
        as_root apt-get install -y libxcb-cursor0 libegl1 libgl1 libxkbcommon-x11-0 libdbus-1-3 libfontconfig1
    fi
    app_works || .venv/bin/python -m comedylocal.desktop.linux check || fail "The app cannot open a window here."
    .venv/bin/python -m comedylocal.desktop.linux install
    echo "ComedyLocal is now in your menu, and its icon in the panel after signing in."
    nohup .venv/bin/python -m comedylocal.desktop.app "$@" >/dev/null 2>&1 &
}

uninstall_app() {
    if ! [ -x .venv/bin/python ] || ! .venv/bin/python -c "import tomlkit, PySide6" 2>/dev/null; then
        fail "There is no app here."
    fi
    .venv/bin/python -m comedylocal.desktop.app --quit 2>/dev/null || true
    .venv/bin/python -m comedylocal.desktop.linux uninstall
    echo "The app is removed from your desktop. The channel is not affected."
}

run() {
    prepare
    if command -v systemctl >/dev/null && [ $# -eq 0 ]; then
        if systemctl is-active --quiet "$SERVICE" 2>/dev/null; then
            fail "ComedyLocal is already running as a service. Stop it first with:  ./start.sh stop"
        elif ! systemctl cat "$SERVICE" >/dev/null 2>&1; then
            echo "To run it in the background and after every reboot:  ./start.sh install-service"
        fi
    fi
    exec .venv/bin/python -m comedylocal "$@"
}

command=${1:-}
case "$command" in
    "" | -*) run "$@" ;;
    install-service) shift; install_service "$@" ;;
    uninstall-service) uninstall_service ;;
    start | stop | restart) need_service; as_root systemctl "$command" "$SERVICE"; echo "Done: $command" ;;
    status) need_service; exec systemctl --no-pager status "$SERVICE" ;;
    logs) logs ;;
    app) shift; app "$@" ;;
    uninstall-app) uninstall_app ;;
    setup) packages; prepare; echo "Everything is installed." ;;
    help) usage ;;
    *) usage >&2; fail "Unknown command: $command" ;;
esac
