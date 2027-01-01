"""raw.death_status for the proven-dead rows of data/death_status_dryrun.jsonl.

Rows that already carry raw.heir_research.death_status (the 2026-12-28 heir research) are left
alone: one answer per row.

Default: rows whose court case came with a public notice or is already on the row from no index
lookup. --include-probate-court adds SC county probate-court index matches (full or middle-initial
name); whether that portal counts as a court index is an open owner question. Never written: the
Lexington probate API rows (fetched with a CAPTCHA solver), surname+given-name-only matches, and
rows geocoded by name."""
import json
from collections import Counter

from _data_items import ROOT, cli, ro

SRC = ROOT / "data" / "death_status_dryrun.jsonl"


def build(args):
    board, plan, counts = ro(), {}, Counter()
    for line in SRC.read_text().splitlines():
        d = json.loads(line)
        if d["proposed_status"] != "proven_dead":
            continue
        r = board.execute("select dedupe_key,json_extract(doc,'$.raw') from listings where id=?",
                          (d["id"],)).fetchone()
        if not r or r[0] != d["dedupe_key"]:
            counts["held: row gone or key changed"] += 1
            continue
        raw = json.loads(r[1] or "{}")
        pr = raw.get("probate") or {}
        heir = (raw.get("heir_research") or {}).get("death_status")
        if heir:
            counts[f"already on the board as raw.heir_research.death_status = {heir}"] += 1
        elif not (pr.get("case_number") or pr.get("es_case_number") or pr.get("nc_estate_file_no")):
            counts["held: case no longer on the row"] += 1
        elif raw.get("death_status"):
            counts["already set"] += 1
        elif pr.get("source") == "lexington_probate_api":
            counts["held: Lexington, fetched with a CAPTCHA solver"] += 1
        elif pr.get("source") and pr.get("match_confidence") not in ("full", "middle_initial"):
            counts["held: name match without a middle name"] += 1
        elif raw.get("geocoded_by_name"):
            counts["held: row located by name only"] += 1
        elif pr.get("source") and not args.include_probate_court:
            counts["held unless --include-probate-court: SC probate court index"] += 1
        else:
            counts["ok: " + ("SC probate court index" if pr.get("source") else "public notice case")] += 1
            plan[d["id"]] = {"key": r[0], "raw": {"death_status": {
                "status": "proven_dead", "as_of": "2026-12-28",
                "date_of_death": d.get("date_of_death"),
                "name_match": pr.get("match_confidence"),
                "sources": [{k: s.get(k) for k in ("source", "date", "dod", "link")}
                            for s in d["sources"] if s.get("counted")]}}}
    return plan, counts


def apply(plan, undo_path, note):
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    with board_lock(str(ROOT), owner=note, wait=2400, poll=10, exclusive=True), open(undo_path, "x") as u:
        for lid, p in plan.items():
            u.write(json.dumps({"id": lid, "raw_added": ["death_status"]}) + "\n")
        u.flush()
        print(patch_rows_by_id({i: {"_expect_key": p["key"], "raw": p["raw"]} for i, p in plan.items()},
                               {"notes": note}, str(ROOT / "docs")))


def undo(undo_path, note):
    from foreclosure_scraper import board_db
    from foreclosure_scraper.web_artifact import board_lock, patch_rows_by_id
    with board_lock(str(ROOT), owner=note + "_undo", wait=2400, poll=10, exclusive=True):
        con, patches = ro(), {}
        for line in open(undo_path):
            lid = json.loads(line)["id"]
            r = con.execute("select dedupe_key from listings where id=?", (lid,)).fetchone()
            if r:
                patches[lid] = {"_expect_key": r[0], "raw": {"death_status": board_db.DELETE_RAW_FIELD}}
        print(patch_rows_by_id(patches, {"notes": note + " undo"}, str(ROOT / "docs")))


if __name__ == "__main__":
    cli("death_status", build, apply=apply, undo=undo,
        extra=lambda ap: ap.add_argument("--include-probate-court", action="store_true"))
