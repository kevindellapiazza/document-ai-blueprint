"""Evaluation tools: the synthetic invoice dataset and, later, the eval runner.

These tools run locally and use the same engine code as the Lambda. The engine
lives in src/ (the Lambda package root, imported as "engine"), so src/ is added
to the import path here when it is missing, for example with
`python -m evals.generator` from the repository root.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

_SRC = str(REPO_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
