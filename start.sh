#!/bin/sh
# Starts ComedyLocal. The first run prepares a private Python environment in .venv
# (this is the only step that needs the internet).
set -e
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    echo "ComedyLocal needs Python 3.11 or newer. Install it, or set PYTHON=/path/to/python3." >&2
    exit 1
fi
if ! .venv/bin/python -c 'import fastapi, uvicorn, PIL' 2>/dev/null; then
    echo "Preparing the Python environment..."
    if ! "$PYTHON" -m venv .venv; then
        echo "On Debian and Ubuntu, install python3-venv first:  sudo apt install python3-venv" >&2
        exit 1
    fi
    .venv/bin/python -m pip install --quiet -r requirements.txt
fi
exec .venv/bin/python -m comedylocal "$@"
