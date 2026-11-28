"""Build a fully offline run directory from a frozen benchmark case (for CI).

Usage: python scripts/ci_case_run.py --case bench/real/cases/py313-03 --out runs/ci
Prints the run directory on the last stdout line.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bench_real  # noqa: E402
import config  # noqa: E402
import util  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build an offline run from a bench case.")
    parser.add_argument("--case", required=True)
    parser.add_argument("--out", required=True, help="run root (the case dir is created inside)")
    args = parser.parse_args(argv)
    case_dir = Path(args.case)
    out_root = Path(args.out)
    out_root.mkdir(parents=True, exist_ok=True)
    case = bench_real.load_case(case_dir)
    summary = bench_real.run_case(case, config.load_defaults(), workdir=out_root)
    run_dir = out_root / util.slugify(str(case.get("case_id")))
    if not (run_dir / "claims").is_dir():
        print(f"[ci-case-run] unexpected run layout at {run_dir}", file=sys.stderr)
        return 2
    print(json_dumps := str(run_dir))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
