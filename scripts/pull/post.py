#!/usr/bin/env python
"""Mac only, the step after collect.sh's append: refresh rows already on the board from the
pulled batches (R5), then enrich the newly landed rows (R40), then, once a day, restamp the sale
stage and follow-up flags (R10).

    post.py            DRY RUN: both steps report; nothing is written or marked
    post.py --apply    land both; each writes its own undo file first

Switches that need no code edit, in data/pull_2026-12/ (or $PULL_BASE):
    post.off   skip both steps
    post.dry   an --apply call runs dry

A batch (vm*/<day>/<slug>, done=0, or the stealth hand-off) is marked `refreshed` only after its
refresh applied, so a failed round is retried. The two steps are independent: one failing does
not stop the other. Undo:
    scripts/refresh_existing_rows.py --undo data/refresh_undo/<file>.jsonl [--apply]
    scripts/enrich_landed.py --undo data/undo/<file>.jsonl [--apply]
(newest run first; both need BOARD_DB set to the board database).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402

# refresh_existing_rows' own default, plus the DEW lien registry: the pull never carries it
EXCLUDE = "sc_public_index,sc_county_rosters,sc_coastal_rosters,sc_dew_lien_registry"
MAX_REFRESH_ROWS = 100_000      # per round; rows are held in memory
MAX_ENRICH_ROWS = 20_000        # per round; enrich_landed holds a board lock while it runs


def pending(base: Path, stealth: Path, max_rows: int) -> list[tuple[Path, Path, str]]:
    """[(stealth_leads dir, marker file, marker text)] still to refresh, up to max_rows."""
    found = []
    head = store.read_manifest(stealth)
    gen = str(head.get("generated_at")) if head else None
    mark = base / "stealth_refreshed"
    if gen and (not mark.exists() or mark.read_text() != gen):
        found.append((stealth, mark, gen))
    for done in sorted(base.glob("vm*/*/*/done")):
        d = done.parent
        if done.read_text().strip() != "0" or (base / (d.relative_to(base).parts[0] + ".failed")).exists():
            continue
        mark = d / "refreshed"
        # a source re-run after being moved aside on the VM lands in the same directory
        if mark.exists() and mark.stat().st_mtime >= done.stat().st_mtime:
            continue
        found.append((d / "batch/stealth_leads", mark, "refreshed\n"))

    out, rows = [], 0
    for root, mark, text in found:
        man = store.read_manifest(root)
        if man is None:
            print(f"post: not refreshed, no manifest: {root}")
            continue
        stats: dict = {}
        n = sum(1 for _ in store.iter_shard_rows(root, man, stats))
        if any(stats.get(k) for k in ("shards_missing", "shards_corrupt", "lines_bad", "count_mismatch")):
            print(f"post: not refreshed, incomplete: {root} {stats}")
            continue
        if out and rows + n > max_rows:
            break
        out.append((root, mark, text))
        rows += n
    return out


def _run(cmd: list[str]) -> bool:
    print("post: " + " ".join(Path(c).name if c.endswith(".py") else c for c in cmd[1:3]), flush=True)
    return subprocess.run(cmd, cwd=REPO).returncode == 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)
    base = Path(os.environ.get("PULL_BASE") or REPO / "data/pull_2026-12")
    stealth = Path(os.environ.get("PULL_STEALTH") or REPO / "docs/handoff/stealth_leads")
    if (base / "post.off").exists():
        print("post: off (post.off)")
        return 0
    apply = a.apply and not (base / "post.dry").exists()
    os.environ.setdefault("BOARD_DB", str(REPO / "board.db"))
    os.environ["NO_BROWSER_NO_SOLVER"] = "1"
    flags = ["--apply"] if apply else []
    ok = True

    batches = pending(base, stealth, int(os.environ.get("PULL_REFRESH_MAX") or MAX_REFRESH_ROWS))
    if batches:
        cmd = [sys.executable, str(REPO / "scripts/refresh_existing_rows.py"),
               "--exclude", EXCLUDE, "--samples", "0", *flags]
        for root, _m, _t in batches:
            cmd += ["--batch-dir", str(root)]
        if _run(cmd):
            for _r, mark, text in batches if apply else []:
                mark.write_text(text)
        else:
            ok = False
            print("post: refresh failed; batches not marked")

    # enrich_landed picks its own rows (landed, not yet stamped), so it needs no batch list.
    # A dry run makes no network calls and looks at a small sample.
    limit = os.environ.get("PULL_ENRICH_MAX") or str(MAX_ENRICH_ROWS)
    cmd = [sys.executable, str(REPO / "scripts/enrich_landed.py"),
           *(["--apply", "--limit", limit] if apply else ["--offline", "--limit", "2000"])]
    if not _run(cmd):
        ok = False
        print("post: enrich failed; rows stay unstamped and are retried")

    # sale stage and follow-up flags move with the calendar: once a day, whatever else landed
    stamp, today = base / "sale_stage_day", date.today().isoformat()
    if not (stamp.exists() and stamp.read_text() == today):
        if _run([sys.executable, str(REPO / "scripts/apply_sale_stage.py"), *flags]):
            if apply:
                base.mkdir(parents=True, exist_ok=True)
                stamp.write_text(today)
        else:
            ok = False
            print("post: sale stage failed; retried next round")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
