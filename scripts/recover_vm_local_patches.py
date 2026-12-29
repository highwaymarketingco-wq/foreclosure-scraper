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

WHAT COUNTS AS "CHANGED". SCOPED, not a fully generic every-field diff (see MEMORY below for
why): only the fields the 8 known wrappers actually write, read directly from each one's own
source (_TOP_FIELDS/_RAW_WATCH_KEYS/_WATCH_KEYS/_SCALAR_WATCH_FIELDS literals in
backfill_gis_attrs_boardwide.py, backfill_mecklenburg_gis_attrs.py, backfill_deed_chain_v2.py,
backfill_mecklenburg_tax.py, backfill_greenville_tax.py, backfill_york_tax.py,
backfill_mecklenburg_code_enforcement.py, backfill_comps.py -- see _SCOPED_TOP_FIELDS /
_SCOPED_RAW_KEYS below for the exact union). For each listing present in both snapshots
(matched by Listing.dedupe_key(), the same narrow identity patch_existing_rows() itself uses
-- see its docstring on why that is the safe choice here, not append_new_rows()'s looser
fuzzy match):
  - Each field in _SCOPED_TOP_FIELDS that differs. street_address is deliberately NOT in this
    set even though gis_attrs_boardwide's own _TOP_FIELDS includes it (a real, legitimate
    fill-when-null case) -- a bulk recovery pass still has no business touching what feeds
    dedupe_key() itself, and the trade-off is explicit: a handful of address fills from this
    window are not recovered, while deed_chain/tax/code_enforcement/comps enrichment (the
    actual multi-week network-cost work) is.
  - Each key in _SCOPED_RAW_KEYS that exists in the CURRENT snapshot's raw, compared by value.
    Only these named top-level raw keys travel in the patch, matching patch_existing_rows()'s
    own MERGE semantics (a raw update merges into the existing raw dict, never replaces it) --
    this is what lets the recovered patch combine safely with whatever the Mac's own board has
    grown under OTHER raw keys since VM1 diverged, instead of clobbering it. A scoped key
    removed between baseline and current (present in baseline, absent now) is reported but not
    patched -- merge semantics have no way to express "delete this key" and none of the 8
    wrappers in question are expected to remove enrichment they or anyone else already wrote.
Rows in CURRENT with no match in baseline (a genuinely NEW row, not expected from this
wrapper set but checked for) are reported, never silently folded into the patch -- patch_
existing_rows() is for existing rows only; a real new row needs append_new_rows() instead,
a human decision this script defers rather than guesses at.

MEMORY: WHY SCOPED, NOT GENERIC. A first version compared every top-level Listing field and
every top-level raw key, keyed on Listing.dedupe_key(), same as patch_existing_rows() itself
reasons about identity. Correct, and covered by the test suite below -- but on VM1's real
~935K-row board (45GB RAM, 8 other live wrappers also needing headroom), holding even a lean
per-row dict for every row of ONE board snapshot climbed past 28GB RSS and climbing, because
the board carries DOZENS of other sources' raw sub-keys accumulated over months, none of which
this recovery needs. Killed before it reached the same swap-exhaustion crisis a full
load_board()-based version hit first (~43GB RSS, swap 100% full, forced an emergency kill --
see this session's own report). Restricting both the baseline map and the per-row diff to only
the ~30 fields these 8 specific wrappers ever touch keeps one row at a lean, bounded size
regardless of how much OTHER enrichment it carries, which is what makes holding the whole
baseline board in memory safe here.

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
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))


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


# The one LAZY_DETAIL_KEYS entry any of the known VM wrappers actually write (comps, per
# backfill_comps.py's own "no raw.comps yet" candidate filter). load_board() merges all five
# (vision, foreclosure_sold_comps, comps, cama, rent_comps) into EVERY row regardless of need
# -- measured here at ~40GB RSS for two full-board loads on VM1 (45GB RAM, 8 other live
# wrappers also needing headroom), which drove swap to 100% full and forced killing the first
# attempt before it took the box down. Streaming via board_stream.iter_board_rows_with_detail()
# with only this one key named avoids materializing the other four (the actually-heavy
# vision/comps-sold/cama/rent-comps blobs) at all, on every row, board-wide.
_NEEDED_DETAIL_KEYS = ("comps",)


def _stream_rows(docs_dir: Path):
    from foreclosure_scraper.board_stream import iter_board_rows_with_detail
    path = Path(docs_dir) / "listings.json.gz"
    yield from iter_board_rows_with_detail(path, keys=_NEEDED_DETAIL_KEYS)


def _row_key(rec: dict) -> str | None:
    """dedupe_key() for a raw board dict, via the SAME lightweight, unvalidated
    Listing.model_construct() pattern append_new_rows()/patch_existing_rows() already use
    (_APPEND_SIG_FIELDS) -- never a full Listing.model_validate() of the whole row."""
    from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS
    from foreclosure_scraper.models import Listing
    light = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS})
    try:
        return light.dedupe_key()
    except Exception:  # noqa: BLE001 - a row with no usable identity contributes nothing here
        return None


# Top-level Listing fields the 8 known wrappers write, read directly from each script's own
# _TOP_FIELDS/_SCALAR_WATCH_FIELDS literal (see the module docstring for exactly which file).
# street_address deliberately excluded -- see MEMORY/WHAT COUNTS AS CHANGED above.
_SCOPED_TOP_FIELDS = (
    "assessed_value", "market_value", "tax_value", "living_sqft", "year_built", "acreage",
    "land_use", "owner_name", "bedrooms", "bathrooms", "lot_size_sqft",
)
# Top-level raw sub-keys the 8 known wrappers write, same sourcing.
_SCOPED_RAW_KEYS = (
    "gis", "gis_attrs", "gis_attrs_full", "owner_name_as_of",           # gis_attrs_* (2 scripts)
    "deed_chain",                                                       # deed_chain_v2
    "multi_year_delinquent_tax", "two_year_delinquent",                 # meck_tax, york_tax
    "_mecklenburg_mydt_checked",                                        # meck_tax
    "greenville_tax_history", "tax_owed",                               # greenville_tax
    "code_enforcement",                                                 # meck_code_enforcement
    "comps", "comps_note", "comps_geo_warning", "comp_median_ppsf",     # comps
    "rent_comps", "rent_median_ppsf", "estimated_monthly_rent",
    "condition_tier", "condition_source", "market_velocity",
)


def _scoped(rec: dict) -> dict:
    """The lean per-row dict actually kept in memory: only the fields/raw-keys the 8 known
    wrappers touch, out of however much else a row's raw carries. This is what keeps the
    baseline map small enough to hold whole -- see MEMORY in the module docstring."""
    out = {f: rec.get(f) for f in _SCOPED_TOP_FIELDS}
    raw = rec.get("raw") or {}
    out["raw"] = {k: raw[k] for k in _SCOPED_RAW_KEYS if k in raw}
    return out


def _dict_diff(current: dict, baseline: dict) -> dict:
    """{field: current_value} for every _SCOPED_TOP_FIELDS entry that differs, plus a "raw"
    sub-dict of every _SCOPED_RAW_KEYS entry that differs, for one already-_scoped() pair.
    Empty dict if nothing differs. Values are already JSON-safe (board_parts parsed them
    straight off disk), so no re-serialization is needed to compare or store them."""
    patch: dict = {}
    for name in _SCOPED_TOP_FIELDS:
        cur_v, base_v = current.get(name), baseline.get(name)
        if cur_v != base_v:
            patch[name] = cur_v

    raw_patch: dict = {}
    cur_raw = current.get("raw") or {}
    base_raw = baseline.get("raw") or {}
    for key, val in cur_raw.items():
        if key not in base_raw or base_raw[key] != val:
            raw_patch[key] = val
    if raw_patch:
        patch["raw"] = raw_patch
    return patch


def build_patches(current_docs: Path, baseline_docs: Path) -> tuple[dict, dict]:
    """Returns (patches, report). Streams BASELINE fully into one lean {key: scoped_row} map
    (only _SCOPED_TOP_FIELDS/_SCOPED_RAW_KEYS kept per row -- see MEMORY in the module
    docstring for why), then streams CURRENT row by row, scoping and diffing each one against
    that map immediately and discarding it -- CURRENT is never held in memory as a whole, so
    peak memory is roughly one lean board map plus one row, not two full boards' worth."""
    print(f"loading baseline board (streaming, scoped): {baseline_docs}")
    baseline: dict[str, dict] = {}
    baseline_dupes = 0
    baseline_count = 0
    for rec in _stream_rows(baseline_docs):
        baseline_count += 1
        key = _row_key(rec)
        if key is None:
            continue
        if key in baseline:
            baseline_dupes += 1
        baseline[key] = _scoped(rec)
    print(f"  {baseline_count:,} rows read, {len(baseline):,} keyed "
          f"({baseline_dupes} duplicate dedupe_key() collision(s))")

    patches: dict[str, dict] = {}
    raw_keys_touched: dict[str, int] = {}
    removed_raw_keys: dict[str, int] = {}
    new_rows: list[str] = []
    current_count = 0

    print(f"streaming current board (scoping + diffing as it goes): {current_docs}")
    for rec in _stream_rows(current_docs):
        current_count += 1
        key = _row_key(rec)
        if key is None:
            continue
        base = baseline.get(key)
        if base is None:
            new_rows.append(key)
            continue
        cur = _scoped(rec)
        # Removed-key detection is independent of whether any OTHER field also changed -- a
        # row that only lost a scoped raw key (everything else unchanged) must still be
        # reported, not skipped because `diff` came out empty. Both sides are already scoped
        # to the same _SCOPED_RAW_KEYS, so this never flags an untracked, unrelated key.
        for rk in base["raw"]:
            if rk not in cur["raw"]:
                removed_raw_keys[rk] = removed_raw_keys.get(rk, 0) + 1
        diff = _dict_diff(cur, base)
        if not diff:
            continue
        patches[key] = diff
        for rk in diff.get("raw", {}):
            raw_keys_touched[rk] = raw_keys_touched.get(rk, 0) + 1
    print(f"  {current_count:,} rows read")

    report = {
        "current_count": current_count,
        "baseline_count": baseline_count,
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
