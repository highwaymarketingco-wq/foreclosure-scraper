#!/usr/bin/env python3
"""Remove "presumed withdrawn" tags that nothing supports. No network.

    BOARD_DB=board.db python scripts/clear_unfounded_pulled.py                 plan (dry run)
    BOARD_DB=board.db python scripts/clear_unfounded_pulled.py --apply
    BOARD_DB=board.db python scripts/clear_unfounded_pulled.py --undo FILE [--apply]

Before 2026-12-24 merge_prior_board() aged every prior row its run did not bring back, also when
the row's source had timed out, errored, or returned nothing or a part. Today's guard
(run_coverage.ran_ok_sources) never ages those, but the tags already written stay until the
source reads the row again. Two kinds are removed:

  run     tagged by the 2026-10-15 run, whose record (docs/run_health.json) shows the row's source
          as not OK or with zero rows
  county  a tax_lien roll row whose county check of its own parcel, dated after the tag and not
          expired, confirms the delinquency (not when the bill names a different owner)

A tagged row with a live row of the same source and parcel is left alone (the live row stands for
the property). The clearing itself is placeholder_twins.repair_reseen(): the tag, the status and
stale_case go, a HOT tier the tag demoted comes back, the intent score and call label are redone.
The plan holds row ids only.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import re
import sqlite3
import sys
import logging
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import structlog  # noqa: E402

import enrich_landed as el  # noqa: E402
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper import call_ready as CR  # noqa: E402
from foreclosure_scraper import tax_binding as TB  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.placeholder_twins import repair_reseen  # noqa: E402
from foreclosure_scraper.verification.core import is_expired  # noqa: E402

NAME = "clear_unfounded_pulled"
#: merge_prior_board's stamp for the run that docs/run_health.json (generated 2026-10-16) records
RUN_STAMP = "2026-10-15T07:45:17.961980Z"
RUN_HEALTH_DAY = "2026-10-16"
#: raw keys the clearing may set or remove
KEYS = ("pulled_sale", "stale_case", "distress_stack", "signal_stack", "intent_score",
        "intent_band", "call_ready")


def failed_sources(health: dict) -> set[str]:
    if not str(health.get("generated_at") or "").startswith(RUN_HEALTH_DAY):
        raise SystemExit("REFUSED: docs/run_health.json is no longer the 2026-10-15 run's record")
    return {s["source"] for s in health.get("sources") or []
            if not s.get("count") or not str(s.get("status") or "").startswith("OK")}


def _parcel_key(source, county, parcel):
    pid = re.sub(r"[^0-9a-z]", "", str(parcel or "").lower())
    return (source, str(county or "").lower(), pid) if len(pid) >= 4 else None


def reason(rec: dict, failed: set[str], today: datetime) -> str | None:
    """"run" or "county" when the row's tag is unsupported, else None."""
    raw = rec.get("raw") or {}
    ps = raw.get("pulled_sale")
    if not isinstance(ps, dict):
        return None
    if ps.get("first_missed_at") == RUN_STAMP and str(rec.get("source") or "") in failed:
        return "run"
    if str(rec.get("listing_type") or "") != "tax_lien":
        return None
    v = TB.decisive_tax_record(raw, today)
    if (v and v.get("verdict") == "confirmed" and not is_expired(v, today)
            and str(v.get("checked_at") or "")[:19] > str(ps.get("first_missed_at") or "9999")[:19]
            and TB.record_checks_row(rec, v)
            and (v.get("evidence") or {}).get("owner_match") != "different"):
        return "county"
    return None


def cleared(rec: dict, today) -> dict | None:
    """The write that clears this row: {"fields", "before", "raw", "raw_before"}."""
    before = json.loads(json.dumps({k: rec["raw"][k] for k in KEYS if k in rec["raw"]}, default=str))
    li = Listing.model_validate(rec)
    repair_reseen([li], today)
    new = li.model_dump(mode="json")
    old_label = rec["raw"].get("call_ready")
    if isinstance(old_label, dict):
        label = CR.call_ready(new, today)
        if not label.get("error") and {k: v for k, v in label.items() if k != "as_of"} != \
                {k: v for k, v in old_label.items() if k != "as_of"}:
            new["raw"]["call_ready"] = label
    raw_new, raw_before = {}, {}
    for k in KEYS:
        now = new["raw"].get(k)
        if now == before.get(k):
            continue
        raw_new[k] = board_db.DELETE_RAW_FIELD if now is None else now
        raw_before[k] = before.get(k)
    fields, old = {}, {}
    if new.get("auction_status") != rec.get("auction_status"):
        fields["auction_status"], old["auction_status"] = new.get("auction_status"), rec.get("auction_status")
    if not raw_new and not fields:
        return None
    return {"raw": raw_new, "raw_before": raw_before, "fields": fields, "before": old}


def select(ro, failed: set[str], today) -> tuple[list, Counter]:
    """One streamed pass: tagged rows to clear, less those a live row of the same source covers."""
    live: set = set()
    picked: list = []
    counts: Counter = Counter()
    shared = board_db._Shared(ro)
    for lid, doc, refs in ro.execute("SELECT id, doc, shared_refs FROM listings ORDER BY id"):
        rec = json.loads(doc)
        key = _parcel_key(rec.get("source"), rec.get("county"), rec.get("parcel_id"))
        if '"pulled_sale"' not in doc and not refs:
            if key:
                live.add(key)
            continue
        rec = shared.inflate(rec, refs)
        if not isinstance((rec.get("raw") or {}).get("pulled_sale"), dict):
            if key:
                live.add(key)
            continue
        counts["tagged rows"] += 1
        why = reason(rec, failed, today)
        if why:
            picked.append((lid, key, why, str(rec.get("source"))))
        else:
            counts["left: nothing shows the tag is wrong"] += 1
    ids = []
    for lid, key, why, source in picked:
        if key and key in live:
            counts["left: a live row of the same source and parcel"] += 1
            continue
        counts[f"clear ({why})"] += 1
        ids.append(lid)
    return ids, counts


def undo(path: Path, ro, docs: Path, apply: bool) -> Counter:
    from foreclosure_scraper.web_artifact import patch_rows_by_id
    n: Counter = Counter()
    patches = {}
    for line in open(path):
        u = json.loads(line)
        r = ro.execute("SELECT dedupe_key FROM listings WHERE id=?", (u["id"],)).fetchone()
        if not r or r[0] != u["key"]:
            n["left: row gone or changed key"] += 1
            continue
        patches[u["id"]] = {"_expect_key": u["key"], **u["before"],
                            "raw": {k: board_db.DELETE_RAW_FIELD if v is None else v
                                    for k, v in u["raw_before"].items()}}
    n["to put back"] = len(patches)
    if apply and patches:
        n["put back"] = patch_rows_by_id(patches, {"notes": NAME + " undo"}, docs)["applied"]
    return n


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo", default="")
    ap.add_argument("--plan", default=str(REPO / "data" / f"{NAME}_plan.json"))
    a = ap.parse_args(argv)
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    db = board_db.db_path()
    if not db or not Path(db).exists():
        print("REFUSED: set BOARD_DB to the board database")
        return 2
    root = Path(db).resolve().parent
    docs = root / "docs"
    if a.apply and not board_db.routes(docs):      # routes() opens read-write; a dry run must not
        print(f"REFUSED: {db} is not the database of {docs}")
        return 2
    ro = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=60)
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    lock = (board_lock(root, owner=NAME, wait=1800, poll=10, exclusive=True)
            if a.apply else contextlib.nullcontext())
    if a.undo:
        with lock:
            print(dict(undo(Path(a.undo), ro, docs, a.apply)))
        return 0

    today = datetime.now(timezone.utc)
    failed = failed_sources(json.loads((REPO / "docs" / "run_health.json").read_text()))
    log = root / "data" / "undo" / f"{NAME}_{today:%Y%m%dT%H%M%SZ}.jsonl"
    effects: Counter = Counter()
    with lock:
        ids, counts = select(ro, failed, today)
        for off in range(0, len(ids), 10000):
            patches, lines = {}, []
            for lid, key, rec in el.load_chunk(ro, ids[off:off + 10000]):
                c = cleared(rec, today.date())
                if not c:
                    continue
                if "distress_stack" in c["raw"]:
                    effects["HOT tier restored"] += 1
                if "call_ready" in c["raw"]:
                    x, y = c["raw_before"]["call_ready"], c["raw"]["call_ready"]
                    effects[f"call {x.get('lane')}/{x.get('tier')} -> {y.get('lane')}/{y.get('tier')}"] += 1
                effects["rows to write"] += 1
                patches[lid] = {"_expect_key": key, **c["fields"], "raw": c["raw"]}
                lines.append(json.dumps({"id": lid, "key": key, "before": c["before"],
                                         "raw_before": c["raw_before"]}, default=str))
            if a.apply and patches:
                log.parent.mkdir(parents=True, exist_ok=True)
                with open(log, "a") as u:
                    u.writelines(x + "\n" for x in lines)
                res = patch_rows_by_id(patches, {"notes": NAME}, docs)
                effects["rows written"] += res["applied"]
                effects["rows stale (changed since read)"] += res["stale"]
    print(json.dumps(dict(sorted(counts.items())), indent=1))
    print(json.dumps(dict(sorted(effects.items(), key=lambda kv: -kv[1])[:16]), indent=1))
    if a.apply:
        print("undo file:", log if log.exists() else "none (nothing written)")
    else:
        Path(a.plan).parent.mkdir(parents=True, exist_ok=True)
        Path(a.plan).write_text(json.dumps(ids))
        print(f"DRY RUN, nothing written. {len(ids):,} ids -> {a.plan}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
