#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec "${POS_PYTHON:-python3}" -u app.py "$@"
