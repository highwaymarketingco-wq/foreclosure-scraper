"""Columbus tax, step 2 (situs cleanup): the scraper writes the bill's raw
address line straight into Listing.street_address, but that line is sometimes
the owner's mailing address, a PO box/care-of line, or (for 83 rows) the county
tax office's own address at 211 Chestnut St -- not where the property sits.

Of the 10 shared addresses that looked office-like by owner-diversity alone,
only 211 Chestnut St held up after reading all 9 others by hand: the rest
(243 Elbow Rd, Near 501 Spring Hill Dr, Near 82 Georgia Rd, 234 Feedmill Rd,
191 L Duncan Dr, 93 Cart Path Dr, 135 E Main St, 1189 Monroe Enzor Rd, 1368
Blackwell Rd) are family compounds, heir-property clusters, or (135 E Main
St) a real downtown commercial block -- genuine shared situs, not a default.

Already run live (2026-12-22). Undo file: data/undo/columbus_situs_cleanup_undo.json
(10,140 entries). Originally written to data/columbus_situs_cleanup_undo.json by this
script's own --undo-out default (which predates the data/undo/ convention); moved into
data/undo/ on 2026-12-23 per operator direction, same content, same entry count, path
only. This copy of the script is committed after the fact per the "any script that writes
to the main board must be committed first" rule; it was not committed at the time it ran.

Clears street_address (moving it to raw.bill_address_line first, so nothing
is lost) only where real evidence says it is not a situs:
  - 211 Chestnut St (the one confirmed office/default address)
  - equals the owner's own parcel-keyed gis.mailing (gis is looked up by
    parcel id, not by this address, so an exact match is independent proof
    this line is a mailing address, not a situs)
  - starts with a PO box, C/O or % line

Every other row with a street_address keeps it, but gets raw.address_basis
stamped so later readers and the dashboard know it is an unverified bill
address line, not a parcel-confirmed situs -- except where gis.mailing exists
and is a genuinely different address, which is closer to being independently
confirmed as plausible (still not certain, no live Columbus parcel layer
exists to fully confirm it).

Comps (the only address-derived enrichment that exists on this source) is
reset on the rows cleared here AND on all P (personal property) rows, since
a comp search means nothing for personal property and nothing for an address
that was never really a situs. Comps is left alone everywhere else.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, "src")
from foreclosure_scraper import board_db  # noqa: E402
from foreclosure_scraper.board_db import DELETE_RAW_FIELD  # noqa: E402

OFFICE_ADDRESSES = {"211 CHESTNUT ST"}
PO_CARE_PAT = re.compile(r"^\s*(P\.?\s?O\.?\s*BOX|C/O\b|%)", re.I)


def norm(s: str | None) -> str:
    return re.sub(r"[^A-Z0-9]+", " ", (s or "").upper()).strip()


def clear_reasons(saddr: str, gis_mailing: str | None) -> list[str]:
    a = saddr.strip().upper()
    reasons = []
    if a in OFFICE_ADDRESSES:
        reasons.append("office_default_address")
    if gis_mailing:
        sa, m = norm(saddr), norm(gis_mailing)
        if sa and sa in m:
            reasons.append("equals_gis_mailing")
    if PO_CARE_PAT.search(saddr):
        reasons.append("po_box_or_care_of_prefix")
    return reasons


def build_plan():
    conn = board_db.connect()
    rows = conn.execute(
        "SELECT id, dedupe_key, doc FROM listings WHERE source='counties_nc.nc_columbus_tax'"
    ).fetchall()
    conn.close()

    undo: dict[str, dict] = {}
    # by_id_patches: raw-only changes (address_basis stamps, comps DELETE_RAW_FIELD resets).
    # Safe for patch_rows_by_id(), which alone understands the DELETE_RAW_FIELD sentinel.
    by_id_patches: dict[int, dict] = {}
    # by_key_patches: the street_address clear + bill_address_line move, keyed by the row's
    # CURRENT dedupe_key for patch_existing_rows(). Deliberately carries no DELETE_RAW_FIELD --
    # patch_existing_rows() does a plain dict.update() on raw and would store the sentinel
    # object literally if it saw one, instead of deleting the key.
    by_key_patches: dict[str, dict] = {}
    stats = {"cleared": 0, "kept_consistent": 0, "kept_unverified": 0,
              "no_address": 0, "comps_reset_cleared": 0, "comps_reset_p_rows": 0}

    for lid, dkey, doc in rows:
        rec = json.loads(doc)
        raw = rec.get("raw") or {}
        saddr = rec.get("street_address")
        gis_mailing = (raw.get("gis") or {}).get("mailing")
        is_p = raw.get("tax_record_type") == "P"
        id_raw_update: dict = {}
        key_raw_update: dict = {}
        key_top_update: dict = {}
        old_raw = {}
        old_top = {}
        is_cleared = False

        if not saddr:
            stats["no_address"] += 1
        else:
            reasons = clear_reasons(saddr, gis_mailing)
            if reasons:
                is_cleared = True
                stats["cleared"] += 1
                old_top["street_address"] = saddr
                old_raw["bill_address_line"] = raw.get("bill_address_line")
                key_top_update["street_address"] = None
                key_raw_update["bill_address_line"] = saddr
                key_raw_update["street_address_cleared_reason"] = {
                    "reasons": reasons, "date": "2026-12-22",
                }
            else:
                consistent = bool(gis_mailing) and norm(saddr) not in norm(gis_mailing)
                old_raw["address_basis"] = raw.get("address_basis")
                id_raw_update["address_basis"] = (
                    "consistent with situs (differs from owner mailing)"
                    if consistent else
                    "county bill address line, not parcel-confirmed"
                )
                if consistent:
                    stats["kept_consistent"] += 1
                else:
                    stats["kept_unverified"] += 1

        if "comps" in raw and (is_cleared or is_p):
            old_raw["comps"] = raw.get("comps")
            id_raw_update["comps"] = DELETE_RAW_FIELD
            if is_cleared:
                stats["comps_reset_cleared"] += 1
            elif is_p:
                stats["comps_reset_p_rows"] += 1

        if not id_raw_update and not key_raw_update and not key_top_update:
            continue

        undo[str(lid)] = {"dedupe_key": dkey, "old_raw": old_raw, "old_top": old_top}
        if id_raw_update:
            by_id_patches[lid] = {"raw": id_raw_update, "_expect_key": dkey}
        if key_raw_update or key_top_update:
            patch = {"raw": key_raw_update}
            patch.update(key_top_update)
            by_key_patches[dkey] = patch

    return stats, undo, by_id_patches, by_key_patches


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--undo-out", default="data/columbus_situs_cleanup_undo.json")
    args = ap.parse_args()

    stats, undo, by_id_patches, by_key_patches = build_plan()
    print(f"stats: {stats}")
    print(f"by-id patches: {len(by_id_patches)}, by-key patches: {len(by_key_patches)}")

    print("\n15 hand-reads (cleared rows):")
    cleared_ids = [k for k, v in undo.items() if v["old_top"].get("street_address")]
    for k in cleared_ids[:15]:
        dkey = undo[k]["dedupe_key"]
        print(f"  {k}: was {undo[k]['old_top']['street_address']!r} -> "
              f"{by_key_patches[dkey]['raw'].get('street_address_cleared_reason')}")

    print("\n5 hand-reads (kept, address_basis stamped):")
    kept_ids = [k for k, v in undo.items() if int(k) in by_id_patches
                and "address_basis" in by_id_patches[int(k)]["raw"]]
    for k in kept_ids[:5]:
        print(f"  {k}: address_basis -> {by_id_patches[int(k)]['raw']['address_basis']!r}")

    if args.apply:
        undo_path = Path(args.undo_out)
        undo_path.parent.mkdir(parents=True, exist_ok=True)
        undo_path.write_text(json.dumps(undo, default=str, indent=1))
        print(f"\nundo file written: {undo_path}")

        # street_address is an identity field (feeds dedupe_key()); patch_rows_by_id()
        # refuses to touch it. These rows all carry a real parcel_id, so the parcel
        # branch of dedupe_key() applies and clearing street_address does not actually
        # change the computed key -- patch_existing_rows() (keyed by dedupe_key, which
        # recomputes and re-keys safely) is the right primitive for this subset. The two
        # patch sets touch disjoint fields (by-id never sets street_address, by-key never
        # carries DELETE_RAW_FIELD) so applying them in either order is safe.
        applied = stale = not_found = 0
        items = list(by_id_patches.items())
        for i in range(0, len(items), 500):
            batch = dict(items[i:i + 500])
            res = board_db.patch_rows_by_id(batch, {"notes": "columbus_situs_cleanup_2026-12-22"})
            applied += res["applied"]
            stale += res["stale"]
            not_found += res["not_found"]
        print(f"by-id (address_basis / comps-only) patches: "
              f"{json.dumps({'applied': applied, 'stale': stale, 'not_found': not_found})}")

        key_items = list(by_key_patches.items())
        k_applied = k_not_found = k_dup = 0
        for i in range(0, len(key_items), 500):
            batch = dict(key_items[i:i + 500])
            res = board_db.patch_existing_rows(batch, {"notes": "columbus_situs_cleanup_2026-12-22"})
            k_applied += res["applied"]
            k_not_found += res["not_found"]
            k_dup += len(res["unsafe_identity_skipped"])
        print(f"by-key (street_address clear) patches: "
              f"{json.dumps({'applied': k_applied, 'not_found': k_not_found, 'unsafe_skipped': k_dup})}")
    else:
        print("\nDRY RUN -- nothing written.")


if __name__ == "__main__":
    main()
