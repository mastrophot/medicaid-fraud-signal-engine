from __future__ import annotations

import argparse
from pathlib import Path

try:
    # Package-style imports (python -m src.main, tests importing src.main)
    from .ingest import create_connection, prepare_tables
    from .output import build_report, write_report
    from .signals import collect_signals
except ImportError:
    # Script-style fallback (python src/main.py)
    from ingest import create_connection, prepare_tables
    from output import build_report, write_report
    from signals import collect_signals


def run_pipeline(medicaid: str, leie: str, nppes: str, output: str, no_gpu: bool = True, tool_version: str = "0.1.0"):
    # --no-gpu is accepted explicitly for portability requirements.
    _ = no_gpu

    con = create_connection()
    prepare_tables(con, medicaid, leie, nppes)
    signal_events = collect_signals(con)
    report = build_report(con, signal_events, tool_version=tool_version)
    write_report(report, output)
    return report


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Medicaid fraud signal detection engine")
    parser.add_argument("--medicaid", required=True, help="Path to medicaid-provider-spending.parquet")
    parser.add_argument("--leie", required=True, help="Path to LEIE UPDATED.csv")
    parser.add_argument("--nppes", required=True, help="Path to NPPES CSV")
    parser.add_argument("--output", required=True, help="Path to output fraud_signals.json")
    parser.add_argument("--tool-version", default="0.1.0")
    parser.add_argument("--no-gpu", action="store_true", help="Force CPU-only path")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    run_pipeline(
        medicaid=args.medicaid,
        leie=args.leie,
        nppes=args.nppes,
        output=str(output_path),
        no_gpu=args.no_gpu,
        tool_version=args.tool_version,
    )
    print(f"fraud report written: {output_path}")


if __name__ == "__main__":
    main()
