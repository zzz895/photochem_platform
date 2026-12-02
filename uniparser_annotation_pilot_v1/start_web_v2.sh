#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PLATFORM_URL="${ANNOTATION_V2_URL:-http://127.0.0.1:8002}"
python check_platform_v2.py "$PLATFORM_URL"
exec bash start_web.sh
