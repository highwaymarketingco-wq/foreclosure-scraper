#!/usr/bin/env python3
"""Generic comps-patch applier for the unattended VM2 loop.

2026-12-21: takes its own board_lock() now (ordinary, not exclusive -- it only
ever calls patch_existing_rows(), never a full load_board() -> write_artifact()
rewrite), so it no longer needs scripts/with_board_lock.sh wrapped around it.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path("/Users/cashhigh/foreclosure-scraper")
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402


def main(patches_path: Path, owner: str, repo: Path = REPO, wait: float = 1800,
         county: str = "Greenville:SC") -> dict:
    with open(patches_path) as f:
        patches = json.load(f)
    print(f"patches to apply: {len(patches):,}")
    with board_lock(repo, owner=owner, wait=wait):
        stats = patch_existing_rows(
            patches,
            {owner: {"candidates": 2000, "matched": len(patches), "counties": [county]}},
            docs_dir=repo / "docs",
        )
    print("APPLIED:", json.dumps(stats))
    return stats


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2], county=sys.argv[3] if len(sys.argv) > 3 else "Greenville:SC")
