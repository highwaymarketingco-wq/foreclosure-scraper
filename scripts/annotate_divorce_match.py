#!/usr/bin/env python3
"""Stamp raw['divorce']['match'] ('agrees' | 'conflict' | 'unverified') on every divorce hit.

A divorce hit is a NAME match on a court party. Audit 2026-09-21: where both the owner and the
matched party carry a middle initial, 41% disagree, which means a different person with the same
first and last name. The scorer already skips the signal on a proven conflict; this stamps the
verdict on the hit itself so anyone filtering the board can see it. Offline, no network.

REWRITTEN 2026-12-14: --apply used to start with `rows = load_board(REPO / "docs")`
unconditionally -- the same OOM risk backfill_sc_divorce.py's own rewrite this same
day fixed. verdict_for() is a pure per-row function (no cross-row ranking or cap),
so one streaming pass is enough: build a Listing only for a row that already has a
hit to annotate. The patch for each row carries its FULL, real raw['divorce'] dict
(not just {"match": v}): party_middle_verdict() mutates `match` into the EXISTING
divorce dict, and patch_existing_rows() merges raw only one level deep, so a patch
of just {"divorce": {"match": v}} would silently wipe that dict's other fields
(fetched_at/case_count/cases/source).

    python scripts/annotate_divorce_match.py            # streams the board, counts only
    python scripts/annotate_divorce_match.py --apply
"""
from __future__ import annotations

import argparse
import copy
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import party_middle_verdict  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock, patch_existing_rows  # noqa: E402

_IDENTITY_FIELDS = ("state", "county", "parcel_id", "street_address", "zip_code",
                    "case_number", "source_url")


def verdict_for(owner, divorce) -> str | None:
    """None when there is no hit to annotate."""
    if not isinstance(divorce, dict) or not divorce.get("case_count"):
        return None
    return party_middle_verdict(owner, [c.get("parties") for c in (divorce.get("cases") or []) if isinstance(c, dict)])


def _dedupe_key(li) -> str | None:
    try:
        return li.dedupe_key()
    except Exception:  # noqa: BLE001 - a row too malformed to key is simply skipped
        return None


def _dry_run() -> int:
    c: Counter = Counter()
    for r in iter_board_rows():
        v = verdict_for(r.get("owner_name"), (r.get("raw") or {}).get("divorce"))
        if v:
            c[v] += 1
    for k, n in c.most_common():
        print(f"  {n:6,}  {k}")
    print("\nDRY RUN, nothing written. Re-run with --apply.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    if not ap.parse_args().apply:
        return _dry_run()

    docs = REPO / "docs"
    targets: list = []
    keys: list = []
    before: list = []
    verdicts: list = []
    for r in iter_board_rows(docs / "listings.json.gz"):
        v = verdict_for(r.get("owner_name"), (r.get("raw") or {}).get("divorce"))
        if not v:
            continue
        li = Listing.model_construct(
            **{k: r.get(k) for k in _IDENTITY_FIELDS}, source=r.get("source"),
            owner_name=r.get("owner_name"),
            raw=r.get("raw") if isinstance(r.get("raw"), dict) else {})
        targets.append(li)
        keys.append(_dedupe_key(li))
        before.append(copy.deepcopy(li.raw.get("divorce")))
        verdicts.append(v)

    for li, v in zip(targets, verdicts):
        li.raw["divorce"]["match"] = v

    key_counts: dict = {}
    for k in keys:
        if k is not None:
            key_counts[k] = key_counts.get(k, 0) + 1
    patches: dict = {}
    c: Counter = Counter()
    for li, key, b4, v in zip(targets, keys, before, verdicts):
        after = li.raw.get("divorce")
        if after == b4 or key is None or key_counts.get(key, 0) > 1:
            continue
        patches[key] = {"raw": {"divorce": after}}
        c[v] += 1

    if not patches:
        print("nothing to annotate (every hit already carries its final verdict).")
        return 0

    with board_lock(REPO, owner="annotate_divorce_match", wait=3600, poll=10, exclusive=True):
        result = patch_existing_rows(
            patches, {"annotate_divorce_match": dict(c)}, docs_dir=docs)
    print(f"annotated {result.get('applied', 0):,} divorce hits {dict(c)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
