#!/usr/bin/env sh
# ===========================================================================
# UNIQLO 四地区商品目录 —— 每周更新（macOS / Linux，可配合 cron）
#
#   crontab -e
#   0 3 * * 1  cd /path/to/get_uniqlo && ./scripts/update_weekly.sh >> /tmp/uniqlo_update.log 2>&1
# ===========================================================================
set -eu

cd "$(dirname "$0")/.."

PY=python3
if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
fi

mkdir -p output/logs
STAMP=$(date +%Y%m%d_%H%M%S)
LOG="output/logs/update_${STAMP}.log"

echo "[$(date -Iseconds)] starting update -> ${LOG}"
set +e
"$PY" -m src.main \
  --markets UK,AU,US,CN \
  --output-dir output \
  --build-web \
  --update \
  --portable-bundle \
  --log-level INFO 2>&1 | tee "$LOG"
CODE=${PIPESTATUS[0]:-$?}
set -e

printf '{"run_at":"%s","exit_code":%s,"log":"%s","host":"%s"}\n' \
  "$(date -Iseconds)" "$CODE" "$LOG" "$(hostname)" > output/update_status.json

# 只保留最近 12 份日志
ls -1t output/logs/update_*.log 2>/dev/null | tail -n +13 | xargs -r rm -f

echo "[$(date -Iseconds)] finished with exit code ${CODE}"
exit "$CODE"
