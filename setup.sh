#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${DATA_DIR:-$ROOT_DIR/data}"
DOWNLOAD_FULL_DATA="${DOWNLOAD_FULL_DATA:-1}"

mkdir -p "$DATA_DIR"

python3 -m pip install --upgrade pip
python3 -m pip install -r "$ROOT_DIR/requirements.txt"

if [[ "$DOWNLOAD_FULL_DATA" != "1" ]]; then
  echo "DOWNLOAD_FULL_DATA=0 -> skipping dataset downloads"
  exit 0
fi

MEDICAID_URL="https://stopendataprod.blob.core.windows.net/datasets/medicaid-provider-spending/2026-02-09/medicaid-provider-spending.parquet"
LEIE_URL="https://oig.hhs.gov/exclusions/downloadables/UPDATED.csv"
NPPES_ZIP_URL="https://download.cms.gov/nppes/NPPES_Data_Dissemination_February_2026_V2.zip"

fetch() {
  local url="$1"
  local out="$2"
  if [[ -f "$out" ]]; then
    echo "exists: $out"
    return
  fi
  echo "downloading: $url"
  curl -L --fail --retry 5 --retry-delay 2 -o "$out" "$url"
}

fetch "$MEDICAID_URL" "$DATA_DIR/medicaid-provider-spending.parquet"
fetch "$LEIE_URL" "$DATA_DIR/UPDATED.csv"
fetch "$NPPES_ZIP_URL" "$DATA_DIR/NPPES_Data_Dissemination_February_2026_V2.zip"

mkdir -p "$DATA_DIR/nppes"
unzip -o "$DATA_DIR/NPPES_Data_Dissemination_February_2026_V2.zip" -d "$DATA_DIR/nppes" >/dev/null

NPPES_CSV="$(find "$DATA_DIR/nppes" -type f -iname '*.csv' | head -n 1 || true)"
if [[ -z "$NPPES_CSV" ]]; then
  echo "ERROR: could not find extracted NPPES CSV"
  exit 1
fi
ln -sf "$NPPES_CSV" "$DATA_DIR/nppes.csv"

echo "setup complete"
echo "medicaid: $DATA_DIR/medicaid-provider-spending.parquet"
echo "leie: $DATA_DIR/UPDATED.csv"
echo "nppes: $DATA_DIR/nppes.csv"
