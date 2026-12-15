"""Replay data/test scenarios under Prism and score them. Usage, from the repo root, uv run python prism/run.py --output-dir prism/runs/new
It uses the runner, the fixture loader, the cached model wrapper and the scoring of the baseline, so the run directory has the same files. Model replies are cached in prism/cache."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "baseline")]  # baseline first, so the name run below is baseline/run.py and not this file

import run as baseline
import prism.engine as prism

if __name__ == "__main__":
    sys.exit(baseline.main((("prism", prism),), ROOT / "prism" / "cache", ROOT / "prism" / "runs"))
