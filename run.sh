#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${DATA_DIR:-$ROOT_DIR/data}"
NO_GPU="${NO_GPU:-1}"

cd "$ROOT_DIR"

EXTRA_ARGS=()
if [[ "$NO_GPU" == "1" ]]; then
  EXTRA_ARGS+=(--no-gpu)
fi

python3 -m src.main \
  --medicaid "$DATA_DIR/medicaid-provider-spending.parquet" \
  --leie "$DATA_DIR/UPDATED.csv" \
  --nppes "$DATA_DIR/nppes.csv" \
  --output "$ROOT_DIR/fraud_signals.json" \
  "${EXTRA_ARGS[@]}"
