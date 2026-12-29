"""Parcel-id format fix from data/parcel_id_format_fix_dryrun_2026-12-24.json (owner already checked
there against the open NC OneMap layer). Sets parcel_id only; keeps the old one in raw."""
import json
from collections import Counter

from _data_items import ROOT, cli, collisions, ro

SRC = ROOT / "data" / "parcel_id_format_fix_dryrun_2026-12-24.json"


def build(_args):
    board, plan, counts, rule = ro(), {}, Counter(), {}
    for e in json.loads(SRC.read_text()):
        r = board.execute("select dedupe_key,county,parcel_id from listings where id=?", (e["id"],)).fetchone()
        if not r or r[1] != e["county"]:
            counts["held: row gone or renumbered"] += 1
        elif r[2] == e["new"]:
            counts["already fixed"] += 1
        elif r[2] != e["old"]:
            counts["held: parcel id changed since the dry run"] += 1
        else:
            plan[e["id"]] = {"key": r[0], "set": {"parcel_id": e["new"]},
                             "raw": {"parcel_id_original": e["old"]}}
            rule[e["id"]] = e["rule"]
    for lid in collisions(board, plan):
        plan.pop(lid)
        counts[f"held: another row already has this parcel ({rule[lid]})"] += 1
    for lid in plan:
        counts[f"ok: {rule[lid]}"] += 1
    return plan, counts


if __name__ == "__main__":
    cli("parcel_format", build)
