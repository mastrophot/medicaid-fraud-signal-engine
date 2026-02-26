# Medicaid Provider Fraud Signal Detection Engine

CLI tool to generate `fraud_signals.json` from Medicaid spending + LEIE + NPPES datasets.

## Requirements

- Python 3.11+
- Ubuntu 22.04+ or macOS 14+
- No GPU required (supports `--no-gpu` CPU mode)

## Quick start

```bash
cd submission
./setup.sh
./run.sh
```

Output:

- `fraud_signals.json`
- `logs/local-validation.log` (smoke-test + test run)

## Manual run

```bash
python3 -m src.main \
  --medicaid data/medicaid-provider-spending.parquet \
  --leie data/UPDATED.csv \
  --nppes data/nppes.csv \
  --output fraud_signals.json \
  --no-gpu
```

## Notes

- `setup.sh` downloads the three required public datasets by default.
- Set `DOWNLOAD_FULL_DATA=0` to skip downloads.
- `run.sh` defaults to CPU mode (`NO_GPU=1`).
- LEIE matching for Signal 1 uses NPI when available, and falls back to name+state (via NPPES) when LEIE NPI is missing.
- Billing-only logic is used for Signals 2/3/4 and profile totals; Signal 1 checks both billing+servicing NPIs as requested.

## Tests

```bash
python3 -m pytest tests/test_signals.py
```
