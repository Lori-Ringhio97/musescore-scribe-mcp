#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PYTHON="$ROOT/.venv/bin/python"
if [ ! -x "$PYTHON" ]; then
    echo "Virtual environment not found. Run: $ROOT/setup.sh" >&2
    exit 1
fi
exec "$PYTHON" "$ROOT/server.py"
