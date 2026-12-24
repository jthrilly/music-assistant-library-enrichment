#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PYTHONDEVMODE=1
if [ -n "${MA_PYTHON:-}" ]; then
    exec "$MA_PYTHON" -m music_assistant --data-dir .data --cache-dir .data/.cache --dev-providers-dir .
fi
exec uv run python -m music_assistant --data-dir .data --cache-dir .data/.cache --dev-providers-dir .
