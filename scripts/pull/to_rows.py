#!/usr/bin/env python
"""Turn finished, not-yet-applied batches into one JSON list for run_scoped_scrapers --load-json.

usage: to_rows.py <rows.json> <rows.dirs>     (base dir: data/pull_2026-12, or PULL_BASE)
"""
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "src"), str(REPO / "scripts")]

import run_scoped_scrapers as R  # noqa: E402
from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402
from foreclosure_scraper.config import RuntimeConfig  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402

# Never landed by this pull: the SC court index, and the DEW lien registry, which is a
# cross-reference for owners already on the board and never a lead of its own.
NO = ("sc_public_index", "sc_county_rosters", "sc_coastal_rosters", "sc_dew_lien_registry")
# Current lists with no sale date, not in main.DATELESS_OK_SOURCES: without this every row is dropped.
DATELESS = ("anderson_acpass_tax",) + tuple("counties_sc." + s for s in (
    "aiken_delinquent_tax edgefield_delinquent_tax greenwood_delinquent_tax laurens_delinquent_tax "
    "marlboro_delinquent_tax sc_delinquent_tax_list sc_dor_delinquent_taxpayers union_delinquent_tax "
    "cherokee_rod orangeburg_scrod sc_countyfusion_rod oconee_flc sumter_surplus clarendon_tax_auction "
    "anderson_sheriff bamberg_sheriff barnwell_sheriff dillon_sheriff sc_wthgis_heir_estate").split()) + (
    "counties_nc.nchfa_reo", "counties_nc.wnc_tax_foreclosures", "city_websites.asheville_min_housing")
MAX_INPUT_ROWS = 100_000


def main(argv: list[str]) -> int:
    base = Path(os.environ.get("PULL_BASE") or REPO / "data/pull_2026-12")
    stealth = Path(os.environ.get("PULL_STEALTH") or REPO / "docs/handoff/stealth_leads")
    out, used = Path(argv[0]), Path(argv[1])
    rows, dirs = [], []
    todo = [p.parent for p in sorted(base.glob("vm*/*/*/done")) if p.read_text().strip() == "0"
            and not (base / (p.relative_to(base).parts[0] + ".failed")).exists()]   # that VM's rsync failed
    head = store.read_manifest(stealth)
    gen = str(head.get("generated_at")) if head else None
    stamp = base / "stealth_applied"
    if gen and (not stamp.exists() or stamp.read_text() != gen):
        todo.insert(0, stealth)
    for d in todo:
        if (d / "applied").exists():
            continue
        if len(rows) >= MAX_INPUT_ROWS:
            break
        root = d if d == stealth else d / "batch/stealth_leads"
        man = store.read_manifest(root)
        if man is None:
            print(f"incomplete, not marked: {d} (no manifest)")
            continue
        man = {**man, "shards": [e for e in man["shards"] if not any(n in str(e.get("file")) for n in NO)]}
        st: dict = {}
        got = [Listing.model_validate(o) for o in store.iter_shard_rows(root, man, st)]
        if any(st.get(k) for k in ("shards_missing", "shards_corrupt", "lines_bad", "count_mismatch")):
            print(f"incomplete, not marked: {d} {st}")
            continue
        rows += [li for li in got if not any(n in (li.source or "") for n in NO)]
        dirs.append(str(d) if d != stealth else "STEALTH " + gen)
    kept, _drops = R.filter_like_orchestrator(rows, RuntimeConfig.from_env().sale_horizon_days, DATELESS)
    out.write_text(json.dumps([li.model_dump(mode="json") for li in kept], default=str))
    used.write_text("\n".join(dirs))
    print(f"batches={len(dirs)} read={len(rows)} kept={len(kept)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
