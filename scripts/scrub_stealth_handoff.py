#!/usr/bin/env python3
"""Rewrite the current stealth hand-off with each lead scrubbed (stealth_handoff_store.scrub_line).

Dry run by default; --apply rewrites docs/handoff/stealth_leads/ (the manifest's header fields are
kept). Git history is not changed. No undo file: the previous shards are the committed ones.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402

_OWN = ("format", "lead_count", "shard_count", "shard_max_bytes", "shards")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--handoff-dir", default=str(REPO / "docs" / "handoff"))
    args = ap.parse_args(argv)
    handoff = Path(args.handoff_dir)
    directory = store.shard_dir(handoff)
    manifest = store.read_manifest(directory)
    if manifest is None:
        print(f"no hand-off manifest in {directory}")
        return 1
    lines: dict[str, list[str]] = {}
    total = changed = 0
    for entry in manifest["shards"]:
        for line in (directory / entry["file"]).read_text().split("\n"):
            if not line.strip():
                continue
            total += 1
            changed += store.scrub_line(line) != line
            lines.setdefault(entry["slug"], []).append(line)
    if total != manifest["lead_count"]:
        print(f"REFUSED: read {total} leads, the manifest says {manifest['lead_count']}")
        return 1
    print(f"{total:,} leads, {changed:,} carry something to remove")
    if args.apply and changed:
        meta = {k: v for k, v in manifest.items() if k not in _OWN}
        store.write_sharded(handoff, meta, lines, max_bytes=manifest.get("shard_max_bytes"),
                            remove_legacy=False)
        print("rewritten")
    elif changed:
        print("DRY RUN: nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
