#!/usr/bin/env python
"""Dry-run (default) cleanup of state_contamination duplicate board rows.
Identity = same logic as run_scoped_scrapers._sigs_of(): (source, IncidentNumber|NID_ID) else
(source, name, addr, city, USTNum). Keeps one canonical per identity (prefers non-null street_address)."""
import collections, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from foreclosure_scraper import web_artifact as wa

DOCS = Path(__file__).resolve().parent.parent / "docs"


def identity(rec):
    src = str(rec.get("source") or "")
    if "state_contamination" not in src:
        return None
    blk = ((rec.get("raw") or {}).get("state_contamination")) or {}
    rid = blk.get("IncidentNumber") or blk.get("NID_ID")
    if rid is not None and str(rid).strip():
        return ("scid", src, str(rid).strip())
    nm = blk.get("IncidentName") or blk.get("SITENAME")
    ad = blk.get("Address") or blk.get("SITEADDR")
    if nm and ad:
        return ("scna", src, str(nm).strip().lower(), str(ad).strip().lower(),
                str(blk.get("CityTown") or blk.get("SITECITY") or "").strip().lower(),
                str(blk.get("USTNum") or "").strip().lower())
    return None


def scan():
    groups = collections.defaultdict(list)  # ident -> [(hash, has_addr, pos)]
    sc_rows = no_id = total = 0
    for pos, rec in enumerate(wa._iter_board_records(DOCS)):
        total += 1
        if "state_contamination" not in str(rec.get("source") or ""):
            continue
        sc_rows += 1
        ident = identity(rec)
        if ident is None:
            no_id += 1
            continue
        raw = rec.get("raw")
        if isinstance(raw, dict):
            raw = dict(raw)
            for k in wa.LAZY_DETAIL_KEYS:
                raw.pop(k, None)
            rec = dict(rec, raw=raw)
        groups[ident].append((wa.row_identity_hash(rec), bool((rec.get("street_address") or "").strip()), pos))
    return total, sc_rows, no_id, groups


def plan(groups):
    drop = []
    per_src = collections.Counter()
    for ident, g in groups.items():
        if len(g) < 2:
            continue
        g = sorted(g, key=lambda t: (not t[1], t[2]))  # addr first, then earliest
        for h, _, _ in g[1:]:
            drop.append(h)
            per_src[ident[1]] += 1
    c = collections.Counter(drop)
    return drop, per_src, sum(1 for h, n in c.items() if n > 1)


if __name__ == "__main__":
    total, sc, noid, groups = scan()
    drop, per_src, hd = plan(groups)
    multi = sum(1 for g in groups.values() if len(g) > 1)
    print(f"board rows scanned: {total:,}; state_contamination rows: {sc:,}; no usable identity: {noid:,}")
    print(f"distinct identities: {len(groups):,}; identities with >1 copy: {multi:,}")
    print(f"DUPLICATES TO REMOVE: {len(drop):,}  (distinct row hashes: {len(set(drop)):,}; hashes shared by >1 row: {hd:,})")
    for s, n in per_src.most_common():
        print(f"  {n:>8,}  {s}")
    json.dump({"drop_hashes": drop}, open("/tmp/sc_dedupe_plan.json", "w"))


def apply(write=False):
    """Count-aware removal via wa.delete_rows(allow_repeats=True). Scan + delete both happen
    INSIDE one board_lock so the plan cannot go stale. Dry-run unless write=True."""
    import os
    os.environ.setdefault("BOARD_DELETE_ALLOW_LARGE", "1")
    sample = []
    with wa.board_lock(owner="dedupe_state_contamination", wait=3600):
        total, sc, noid, groups = scan()
        drop, per_src, _ = plan(groups)
        print(f"plan: {len(drop):,} rows to remove of {total:,}; per source {dict(per_src)}", flush=True)
        r = wa.delete_rows(drop, {"note": "dedupe_state_contamination"}, DOCS,
                           allow_repeats=True, dry_run=not write, sample_out=sample)
    print(r)
    for h, f, d in sample:
        print(f"  hash {h[:12]} copies_on_board={f} removing={d} keeping={f-d}")
    return r


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] in ("--dry", "--write"):
    apply(write=sys.argv[1] == "--write")
