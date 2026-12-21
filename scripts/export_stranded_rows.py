"""Export existing board rows that are stranded on this machine (present here, absent from a
reference machine's fingerprint index) -- the read side of the stranded-row transfer described
in reconcile_board_sources.py's docstring (2026-12-21 three-way reconciliation, owner request).

Unlike export_new_listings_for_county.py (which re-SCRAPES live and diffs against this
machine's own board), this script does NOT touch any live source: it streams THIS machine's
board, keeps full Listing objects for rows whose dedupe_key is (a) absent from the reference
fingerprint JSONL (scripts/reconcile_board_sources.py fingerprint's output, copied over from
the reference machine) and (b) optionally restricted to one or more `--source` slugs, and
writes them in the same {source, exported_at, host, new_listings:[...]} shape
apply_exported_listings.py already reads. No board_lock, no write -- read-only against this
machine's board.

"Identity-safe keys only": a row whose dedupe_key() raises (no parcel, no address) is skipped
and counted, never exported -- there is no safe way to dedupe it against the destination board,
so transferring it risks a silent duplicate.

Usage (on the VM, after copying the reference machine's fingerprint file here):
    .venv/bin/python3.12 scripts/export_stranded_rows.py \\
        --docs docs --reference /tmp/mac_fingerprint.jsonl \\
        --source counties_nc.nc_ecourts_estates --out /tmp/nc_estates_stranded.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--docs", default="docs")
    ap.add_argument("--reference", required=True,
                     help="fingerprint JSONL from reconcile_board_sources.py fingerprint")
    ap.add_argument("--source", action="append", default=None,
                     help="restrict to this source slug, repeatable; omit for all sources")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    from foreclosure_scraper.models import Listing
    from reconcile_board_sources import _iter_rows_full

    print(f"loading reference index from {args.reference}...", file=sys.stderr)
    ref_keys: set[str] = set()
    with open(args.reference) as fh:
        for line in fh:
            line = line.strip()
            if line:
                ref_keys.add(json.loads(line)["key"])
    print(f"reference index: {len(ref_keys)} key(s)", file=sys.stderr)

    wanted_sources = set(args.source) if args.source else None
    board_path = Path(args.docs) / "listings.json.gz"

    stranded: list[Listing] = []
    seen_keys: set[str] = set()
    total = 0
    no_key = 0
    dup_within = 0
    by_source: dict[str, int] = {}

    for rec in _iter_rows_full(board_path):
        total += 1
        source = rec.get("source") or "unknown"
        if wanted_sources is not None and source not in wanted_sources:
            continue
        try:
            li = Listing.model_validate(rec)
        except Exception:  # noqa: BLE001
            no_key += 1
            continue
        try:
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            no_key += 1
            continue
        if key in ref_keys:
            continue
        if key in seen_keys:
            dup_within += 1
            continue
        seen_keys.add(key)
        stranded.append(li)
        by_source[source] = by_source.get(source, 0) + 1
        if total % 100000 == 0:
            print(f"...{total} rows scanned, {len(stranded)} stranded so far", file=sys.stderr)

    print(f"scanned {total} row(s); stranded={len(stranded)} by_source={by_source} "
          f"no_dedupe_key_skipped={no_key} dup_within_this_export_skipped={dup_within}")

    payload = {
        "source": next(iter(by_source)) if len(by_source) == 1 else ",".join(sorted(by_source)),
        "by_source": by_source,
        "exported_at": __import__("datetime").datetime.utcnow().isoformat() + "Z",
        "host": __import__("os").uname().nodename,
        "reference_file": args.reference,
        "new_listings": [li.model_dump(mode="json") for li in stranded],
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, ensure_ascii=False))
    print(f"wrote {len(stranded)} listing(s) to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
