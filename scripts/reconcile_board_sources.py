"""Cross-machine board reconciliation (2026-12-21, owner request via peer session).

THE PROBLEM. Three board copies exist (Mac ~987K rows, VM1 ~990K rows, VM3's database
~985K rows) and can diverge in two ways: (1) a row exists on a VM but not on the Mac at
all (an append that never made it back -- known example: ~21,759 NC eCourts estate rows
appended on VM1 on 12/20), and (2) a row exists on both, but one side has enrichment
(comps, tax_aging, gis_attrs, deed_chain) the other lacks.

THE APPROACH -- streaming both ends, never a full load.

  fingerprint mode (run on the REFERENCE machine, e.g. the Mac):
    streams the board with foreclosure_scraper.board_stream.iter_board_rows (light
    fields only, the same pattern export_new_listings_for_county.py already uses for
    its existing-keys scan), computes each row's dedupe_key() and a tiny enrichment
    flag set, and writes ONE compact JSONL file: {key, source, comps, tax, gis,
    deed_chain}. Per-row memory is O(1); nothing board-shaped is held at once.

  compare mode (run on the OTHER machine, e.g. a VM):
    loads the reference machine's fingerprint JSONL into a dict (small: one short key
    plus four booleans and a source slug per row, not full Listing objects -- this is
    what keeps a ~987K-entry index a kept, deliberate exception to "never fully load
    the board": the board's full rows (photos, raw blobs, detail) never enter memory,
    only this flat index does), then streams ITS OWN board the same way and buckets
    every row by source into: missing_from_reference (key not in the index at all --
    stranded appends) and enrichment_gap_<field> (key present on both sides, this
    side has the flag, the reference side's fingerprint says it doesn't).

Usage:
    # on the Mac:
    .venv/bin/python3.12 scripts/reconcile_board_sources.py fingerprint \\
        --docs docs --out /tmp/mac_fingerprint.jsonl

    # scp /tmp/mac_fingerprint.jsonl to the VM, then on the VM:
    .venv/bin/python3.12 scripts/reconcile_board_sources.py compare \\
        --docs docs --reference /tmp/mac_fingerprint.jsonl --out /tmp/vm1_vs_mac.json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

_ENRICH_FIELDS = ("comps", "tax", "gis", "deed_chain")


def _light_listing(rec: dict):
    from foreclosure_scraper.models import Listing
    return Listing.model_construct(**{
        k: rec.get(k) for k in
        ("state", "county", "parcel_id", "street_address", "zip_code",
         "case_number", "source_url", "listing_type")
    })


def _fingerprint_row(rec: dict) -> dict:
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    return {
        "source": rec.get("source"),
        "comps": bool(raw.get("comps")),
        "tax": bool(raw.get("tax_owed") or raw.get("two_year_delinquent")),
        "gis": bool(raw.get("gis") or raw.get("gis_attrs") or raw.get("gis_attrs_full")),
        "deed_chain": bool(isinstance(raw.get("deed_chain"), dict) and raw.get("deed_chain")),
    }


def _iter_rows_full(board_path: Path):
    """Like board_stream.iter_board_rows, but never strips raw/detail -- that function
    hardcodes drop_detail=True for a BOARD_DB-routed board (board_db.iter_records), which
    would silently blank out raw.comps/raw.gis/etc. for the enrichment-gap comparison."""
    from foreclosure_scraper.board_stream import iter_board_rows
    try:
        from foreclosure_scraper import board_db
        if board_db.routes_path(board_path):
            yield from board_db.iter_records(drop_detail=False)
            return
    except Exception:  # noqa: BLE001 -- no board_db module on this checkout, or not routed
        pass
    yield from iter_board_rows(board_path)


def cmd_fingerprint(args: argparse.Namespace) -> int:
    board_path = Path(args.docs) / "listings.json.gz"
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    skipped = 0
    with out_path.open("w") as fh:
        for rec in _iter_rows_full(board_path):
            li = _light_listing(rec)
            try:
                key = li.dedupe_key()
            except Exception:  # noqa: BLE001
                skipped += 1
                continue
            fp = _fingerprint_row(rec)
            fp["key"] = key
            fh.write(json.dumps(fp, ensure_ascii=False) + "\n")
            n += 1
            if n % 100000 == 0:
                print(f"...{n} rows fingerprinted", file=sys.stderr)
    print(f"wrote {n} fingerprint(s) ({skipped} skipped, no dedupe_key) to {out_path}")
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    print(f"loading reference index from {args.reference}...", file=sys.stderr)
    ref: dict[str, dict] = {}
    with open(args.reference) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            ref[row["key"]] = row
    print(f"reference index: {len(ref)} key(s)", file=sys.stderr)

    board_path = Path(args.docs) / "listings.json.gz"
    missing_by_source: dict[str, int] = defaultdict(int)
    missing_examples: dict[str, list[str]] = defaultdict(list)
    gap_by_source_field: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    total = 0
    no_key = 0

    for rec in _iter_rows_full(board_path):
        total += 1
        li = _light_listing(rec)
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            no_key += 1
            continue
        source = rec.get("source") or "unknown"
        fp = _fingerprint_row(rec)
        ref_row = ref.get(key)
        if ref_row is None:
            missing_by_source[source] += 1
            if len(missing_examples[source]) < 5:
                missing_examples[source].append(key)
            continue
        for field in _ENRICH_FIELDS:
            if fp[field] and not ref_row.get(field):
                gap_by_source_field[source][field] += 1
        if total % 100000 == 0:
            print(f"...{total} rows compared", file=sys.stderr)

    result = {
        "this_machine_total_rows": total,
        "no_dedupe_key": no_key,
        "reference_total_keys": len(ref),
        "missing_from_reference_by_source": dict(sorted(
            missing_by_source.items(), key=lambda kv: -kv[1])),
        "missing_from_reference_total": sum(missing_by_source.values()),
        "missing_examples_by_source": dict(missing_examples),
        "enrichment_gap_by_source": {
            src: dict(fields) for src, fields in gap_by_source_field.items()
        },
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2))
    print(json.dumps({k: v for k, v in result.items()
                       if k not in ("missing_examples_by_source",)}, indent=2))
    print(f"full result written to {out_path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    fp = sub.add_parser("fingerprint")
    fp.add_argument("--docs", default="docs")
    fp.add_argument("--out", required=True)
    fp.set_defaults(fn=cmd_fingerprint)

    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("--docs", default="docs")
    cmp_.add_argument("--reference", required=True)
    cmp_.add_argument("--out", required=True)
    cmp_.set_defaults(fn=cmd_compare)

    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
