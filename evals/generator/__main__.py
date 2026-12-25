"""Command line: python -m evals.generator --out evals/dataset"""

import argparse
from pathlib import Path

from evals import REPO_ROOT
from evals.generator.dataset import generate, summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Write the synthetic invoice dataset.")
    parser.add_argument(
        "--out", type=Path, default=REPO_ROOT / "evals" / "dataset",
        help="output folder (default: evals/dataset)",
    )
    args = parser.parse_args()
    rows = generate(args.out)
    print(f"Wrote {len(rows)} invoices and expected.jsonl to {args.out}")
    print(summary(rows))


if __name__ == "__main__":
    main()
