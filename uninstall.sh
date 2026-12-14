#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="${VENV_DIR:-$SCRIPT_DIR/venv}"
KEEP_CONFIG=false

if [[ "${1:-}" == "--keep-config" ]]; then
    KEEP_CONFIG=true
fi

echo "=== DAIS Linux Uninstaller ==="

# 1. Stop running DAIS processes
if command -v pkill >/dev/null 2>&1; then
    pkill -f "$SCRIPT_DIR/(agent|gui)\.py" 2>/dev/null || true
    pkill -x "dais" 2>/dev/null || true
    pkill -x "dais-gui" 2>/dev/null || true
    pkill -x "dais-cli" 2>/dev/null || true
fi

# 2. Remove XDG autostart entry
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
AUTOSTART_FILE="$CONFIG_HOME/autostart/dais.desktop"
if [[ -f "$AUTOSTART_FILE" ]]; then
    rm -f "$AUTOSTART_FILE"
    echo "Removed autostart entry: $AUTOSTART_FILE"
fi

# 3. Uninstall package and remove virtual environment(s)
for candidate in "$VENV_DIR" "$SCRIPT_DIR/dais_env"; do
    if [[ -d "$candidate" ]]; then
        if [[ -x "$candidate/bin/pip" ]]; then
            echo "Uninstalling dais package from $candidate..."
            "$candidate/bin/pip" uninstall -y dais >/dev/null 2>&1 || true
        fi
        echo "Removing virtual environment at $candidate..."
        rm -rf "$candidate"
    fi
done

# 4. Clean up build/cache artifacts in repository
for artifact in dais.egg-info build dist .pytest_cache; do
    if [[ -e "$SCRIPT_DIR/$artifact" ]]; then
        rm -rf "$SCRIPT_DIR/$artifact"
        echo "Removed $SCRIPT_DIR/$artifact"
    fi
done
find "$SCRIPT_DIR" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true

# 5. Remove per-user config and logs unless --keep-config is passed
if [[ "$KEEP_CONFIG" == "false" ]]; then
    CONFIG_DIR="$CONFIG_HOME/dais"
    if [[ -d "$CONFIG_DIR" ]]; then
        rm -rf "$CONFIG_DIR"
        echo "Removed config and logs at $CONFIG_DIR"
    fi
    if [[ -n "${DAIS_CONFIG:-}" && -f "${DAIS_CONFIG}" ]]; then
        rm -f "${DAIS_CONFIG}"
        echo "Removed custom config at ${DAIS_CONFIG}"
    fi
else
    echo "Keeping configuration files (--keep-config specified)."
fi

echo ""
echo "=== Uninstall Complete ==="
