#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON=${PYTHON:-python3}

"$PYTHON" -m venv "$ROOT/.venv"
"$ROOT/.venv/bin/python" -m pip install --upgrade pip
"$ROOT/.venv/bin/python" -m pip install -r "$ROOT/requirements.txt"
"$ROOT/.venv/bin/python" "$ROOT/scripts/install_plugin.py" "$@"
"$ROOT/.venv/bin/python" "$ROOT/scripts/doctor.py"
printf '\nSetup complete. Print the configuration for your MCP client with:\n  %s\n\nTo edit the score open in MuseScore, also enable the bridge: in MuseScore Studio, Plugins > Manage plugins, enable the MuseScore Scribe MCP Bridge, then run it from the Plugins menu.\n' "$ROOT/.venv/bin/python $ROOT/scripts/print_client_configs.py --scores <your scores folder>"
