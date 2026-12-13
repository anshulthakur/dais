#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${VENV_DIR:-$SCRIPT_DIR/venv}"
INSTALL_TARGET="."

if [[ "${1:-}" == "--dev" ]]; then
    INSTALL_TARGET=".[dev]"
fi

echo "=== DAIS Linux Installer ==="

if ! command -v python3 >/dev/null 2>&1; then
    echo "Error: python3 is required (>= 3.10)." >&2
    exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"Error: Python 3.10+ is required (found {sys.version.split()[0]}).")
PY

# Install system packages on Debian/Ubuntu if apt-get is available
if command -v apt-get >/dev/null 2>&1; then
    echo "Installing system dependencies (PortAudio, PulseAudio utils, playerctl, espeak-ng)..."
    SUDO=""
    if [[ "$(id -u)" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
    fi
    $SUDO apt-get update
    $SUDO apt-get install -y python3-venv libportaudio2 pulseaudio-utils playerctl espeak-ng libxcb-cursor0
else
    echo "Note: apt-get not found. Please ensure PortAudio, pactl, playerctl, and espeak-ng are installed."
fi

if [[ ! -d "$VENV_DIR" ]]; then
    echo "Creating virtual environment at $VENV_DIR..."
    python3 -m venv "$VENV_DIR"
fi

echo "Installing DAIS Python dependencies..."
"$VENV_DIR/bin/pip" install --upgrade pip
"$VENV_DIR/bin/pip" install -e "$INSTALL_TARGET"

CONFIG_PATH="$("$VENV_DIR/bin/python" -c "import dais_config; print(dais_config.ensure_config_file())")"

echo ""
echo "=== Installation Complete ==="
echo "Config file: $CONFIG_PATH"
echo "Activate venv: source \"$VENV_DIR/bin/activate\""
echo "Run CLI:       dais"
echo "Run GUI:       dais-gui"
