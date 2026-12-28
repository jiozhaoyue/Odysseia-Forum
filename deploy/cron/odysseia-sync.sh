#!/usr/bin/env bash
# 形态 D：无常驻 Gateway 定时增量同步脚本（供 cron / systemd timer / CI 调用）
set -euo pipefail

PROFILE="${ODY_PROFILE:-stealth}"
PY="${ODY_PYTHON:-.venv/bin/python}"

"$PY" -m ody_runtime --profile "$PROFILE" doctor
"$PY" -m ody_runtime --profile "$PROFILE" migrate
"$PY" -m ody_runtime --profile "$PROFILE" discover
"$PY" -m ody_runtime --profile "$PROFILE" worker --kind crawl --drain

if [[ -n "${ODY_CF_D1_DATABASE_ID:-}" ]]; then
  "$PY" -m ody_runtime --profile "$PROFILE" push-d1
fi
