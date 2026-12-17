#!/usr/bin/env python3
"""Recover a VM's un-exported local enrichment as a replayable patch (2026-12-17).

WHY THIS EXISTS. VM1's patch-export mechanism (PATCH_EXPORT_DIR -> sync_vm_patch_exports.py,
see that script's own docstring) silently went unset for ~26 days (last export Nov 21; see
this session's report). During that window VM1's 8 continuous backfill wrappers (meck_tax,
greenville_tax, york_tax, deed_chain_v2, gis_attrs_boardwide, meck_gis_attrs,
meck_code_enforcement, comps) kept enriching VM1's LOCAL board with no path back to the Mac
or origin. The usual mechanism only captures a patch AT THE MOMENT it is applied -- there is
nothing to retroactively pull for a window where it was never capturing anything. This
script reconstructs an equivalent patch after the fact, by diffing VM1's CURRENT on-disk
board against the board state at VM1's own git HEAD (the last point VM1's local work and
origin's history actually agreed), then writing it in the exact shape
sync_vm_patch_exports.py already knows how to pull and replay -- no new replay mechanism,
just a different way of producing its input.

WHAT COUNTS AS "CHANGED". For each listing present in both snapshots (matched by
Listing.dedupe_key(), the same narrow identity patch_existing_rows() itself uses -- see its
docstring on why that is the safe choice here, not append_new_rows()'s looser fuzzy match):
  - Every top-level Listing field EXCEPT the identity fields that feed dedupe_key() itself
    (source_url, street_address, city, state, zip_code, county, parcel_id, case_number -- a
    bulk recovery pass has no business silently rewriting what identifies a row) and the
    provenance timestamps (first_seen, last_seen -- these move on every touch regardless of
    real content change, and including them would make EVERY row look "changed").
  - Every top-level KEY of `raw` that exists in the CURRENT snapshot, compared by value. Only
    top-level raw keys travel in the patch, matching patch_existing_rows()'s own MERGE
    semantics (a raw update merges into the existing raw dict, never replaces it) -- this is
    what lets the recovered patch combine safely with whatever the Mac's own board has grown
    under OTHER raw keys since VM1 diverged, instead of clobbering it. A raw key removed
    between baseline and current (present in baseline, absent now) is reported but not
    patched -- merge semantics have no way to express "delete this key" and none of the 8
    wrappers in question are expected to remove enrichment they or anyone else already wrote.
Rows in CURRENT with no match in baseline (a genuinely NEW row, not expected from this
wrapper set but checked for) are reported, never silently folded into the patch -- patch_
existing_rows() is for existing rows only; a real new row needs append_new_rows() instead,
a human decision this script defers rather than guesses at.

USAGE (run ON the VM, in its own checkout -- needs both the live on-disk board AND VM1's own
git history, which is exactly where both already are):
    cd /home/opc/foreclosure-scraper
    .venv/bin/python3.12 scripts/recover_vm_local_patches.py --dry-run     # report only
    .venv/bin/python3.12 scripts/recover_vm_local_patches.py               # writes the export

Writes one file into PATCH_EXPORT_DIR (default docs/../patch_export, matching
sync_vm_patch_exports.py's DEFAULT_VM_EXPORT_DIR), named the same way the live export path
names its files (f"{epoch}_{8 hex}.json"), so the existing pull+replay script picks it up with
no special-casing at all.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

# Fields dedupe_key() itself is built from (see Listing.dedupe_key()) -- excluded from the
# generic field diff: a bulk recovery pass has no business silently rewriting row identity.
_IDENTITY_FIELDS = {"source_url", "street_address", "city", "state", "zip_code", "county",
                    "parcel_id", "case_number"}
# Provenance timestamps that move on every touch regardless of real content change.
_PROVENANCE_FIELDS = {"first_seen", "last_seen"}


def _export_baseline(repo: str, commit: str, dest: Path) -> Path:
    """`docs/` as it existed at `commit`, exported (not checked out -- no working-tree
    interaction at all) into dest/docs. git archive reads straight from the object store."""
    dest.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "-C", repo, "archive", commit, "--", "docs"],
        capture_output=True, check=True,
    )
    subprocess.run(["tar", "-x", "-C", str(dest)], input=proc.stdout, check=True)
    return dest / "docs"


def _board_map(docs_dir: Path, allow_large: bool = True) -> dict:
    if allow_large:
        os.environ["BOARD_LOAD_ALLOW_LARGE"] = "1"
    from foreclosure_scraper.web_artifact import load_board
    listings = load_board(docs_dir)
    out: dict[str, object] = {}
    dupes = 0
    for li in listings:
        k = li.dedupe_key()
        if k in out:
            dupes += 1
        out[k] = li  # last one wins, same as how a dict naturally resolves a collision
    if dupes:
        print(f"  note: {dupes} duplicate dedupe_key() collision(s) in {docs_dir} "
              f"(pre-existing on the board, not introduced by this diff)")
    return out


def _field_diff(current, baseline) -> dict:
    """{field: current_value} for every top-level Listing field (excluding identity +
    provenance) that differs, plus a "raw" sub-dict of every top-level raw key that differs,
    for one matched (current, baseline) pair. Empty dict if nothing differs."""
    patch: dict = {}
    for name in type(current).model_fields:
        if name in _IDENTITY_FIELDS or name in _PROVENANCE_FIELDS or name == "raw":
            continue
        cur_v = getattr(current, name)
        base_v = getattr(baseline, name)
        if cur_v != base_v:
            # JSON-safe: enums/datetimes need a plain value, not the live Python object.
            patch[name] = json.loads(current.model_dump_json(include={name}))[name]

    raw_patch: dict = {}
    cur_raw, base_raw = current.raw or {}, baseline.raw or {}
    for key, val in cur_raw.items():
        if key not in base_raw or base_raw[key] != val:
            raw_patch[key] = val
    if raw_patch:
        patch["raw"] = raw_patch
    return patch


def build_patches(current_docs: Path, baseline_docs: Path) -> tuple[dict, dict]:
    """Returns (patches, report). report has counts and the list of raw keys touched, lists
    of removed-raw-key and new-row cases (reported, never silently folded in)."""
    print(f"loading current board: {current_docs}")
    current = _board_map(current_docs)
    print(f"  {len(current):,} listings")
    print(f"loading baseline board: {baseline_docs}")
    baseline = _board_map(baseline_docs)
    print(f"  {len(baseline):,} listings")

    patches: dict[str, dict] = {}
    raw_keys_touched: dict[str, int] = {}
    removed_raw_keys: dict[str, int] = {}
    new_rows: list[str] = []

    for key, cur in current.items():
        base = baseline.get(key)
        if base is None:
            new_rows.append(key)
            continue
        # Removed-key detection is independent of whether any OTHER field also changed --
        # a row that only lost a raw key (every other field, including raw's other keys,
        # unchanged) must still be reported, not skipped because `diff` came out empty.
        cur_raw, base_raw = cur.raw or {}, base.raw or {}
        for rk in base_raw:
            if rk not in cur_raw:
                removed_raw_keys[rk] = removed_raw_keys.get(rk, 0) + 1
        diff = _field_diff(cur, base)
        if not diff:
            continue
        patches[key] = diff
        for rk in diff.get("raw", {}):
            raw_keys_touched[rk] = raw_keys_touched.get(rk, 0) + 1

    report = {
        "current_count": len(current),
        "baseline_count": len(baseline),
        "changed_rows": len(patches),
        "raw_keys_touched": dict(sorted(raw_keys_touched.items(), key=lambda kv: -kv[1])),
        "new_rows_not_patched": len(new_rows),
        "new_row_sample": new_rows[:10],
        "removed_raw_keys_not_patched": dict(sorted(removed_raw_keys.items(), key=lambda kv: -kv[1])),
    }
    return patches, report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", default=str(REPO))
    ap.add_argument("--docs-dir", default=None, help="default: <repo>/docs")
    ap.add_argument("--baseline-commit", default="HEAD")
    ap.add_argument("--export-dir", default=None, help="default: <repo>/patch_export")
    ap.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    args = ap.parse_args()

    repo = args.repo
    current_docs = Path(args.docs_dir) if args.docs_dir else Path(repo) / "docs"
    export_dir = Path(args.export_dir) if args.export_dir else Path(repo) / "patch_export"

    commit = subprocess.run(
        ["git", "-C", repo, "rev-parse", args.baseline_commit],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    print(f"baseline commit: {commit}")

    with tempfile.TemporaryDirectory(prefix="recover_vm_patches_") as tmp:
        baseline_docs = _export_baseline(repo, commit, Path(tmp))
        patches, report = build_patches(current_docs, baseline_docs)

    print(f"=== report === {json.dumps(report, indent=2)}")

    if not patches:
        print("nothing to recover: current board is field-identical to the baseline at every "
              "matched row")
        return 0

    if args.dry_run:
        print(f"dry run: would write {len(patches)} row patch(es), nothing written")
        return 0

    export_dir.mkdir(parents=True, exist_ok=True)
    out = export_dir / f"{int(time.time())}_{uuid.uuid4().hex[:8]}.json"
    out.write_text(json.dumps({
        "exported_at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        "host": os.uname().nodename if hasattr(os, "uname") else "unknown",
        "docs_dir": str(current_docs),
        "summary": {"recovery": "recover_vm_local_patches.py", "baseline_commit": commit, **report},
        "patches": patches,
    }, ensure_ascii=False, default=str), encoding="utf-8")
    print(f"wrote {out} ({len(patches):,} row patches)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
