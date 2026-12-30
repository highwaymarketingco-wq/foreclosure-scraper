#!/usr/bin/env python3
"""Read-only pull of the county parcel layers scripts/fix_rutherford_and_hot_rows.py checks rows
against: owner and mailing, building figures and (Rutherford) heated area.

  Rutherford  the whole layer
  Buncombe    the parcels of heir rows, and of rows labelled land that are HOT or WARM
  Pickens     the parcels of heir rows

Writes {county: [attribute dicts]} to --out. One page at a time with a pause; any error stops.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper import board_db  # noqa: E402

HEIR = "counties_nc.nc_heir_estate_parcels"
RUTHERFORD = "https://gis.rutherfordcountync.gov/server/rest/services/MapMetricsServiceRutherford/MapServer/7/query"
BUNCOMBE = "https://gis.buncombecounty.org/arcgis/rest/services/property_bc_dis/MapServer/1/query"
PICKENS = "https://services1.arcgis.com/59960rq18IxUcAVI/arcgis/rest/services/Pickens_Open_data/FeatureServer/6/query"
FIELDS = {
    "Rutherford": ("Parcel_Number,PIN,Property_Owner,Physical_Address,Land_Class,Owner_Mailing_Address_1,"
                   "Owner_Mailing_Address_2,Owner_Mailing_Address_City,Owner_Mailing_Address_State,"
                   "Owner_Mailing_Address_Zip,Total_Building_Value_Assessed,Total_Outbuilding_Value,Heated_Area"),
    "Buncombe": "pin,pinext,owner,Address,CityName,State,Zipcode,BuildingValue,ImprovementValue,Class",
    "Pickens": "PIN,NAME1,NAME2,ADD1,CITY,STATE,ZIP",
}


def ask(http: httpx.Client, url: str, data: dict) -> dict:
    r = http.post(url, data=dict(data, returnGeometry="false", f="json"))
    body = r.json()
    if r.status_code != 200 or body.get("error"):
        sys.exit(f"stopped: {url.split('/')[2]} {r.status_code} {body.get('error')}")
    time.sleep(1.5)
    return body


def wanted_pins() -> dict:
    conn = board_db.connect_ro(board_db.db_path())
    shared = board_db._Shared(conn)
    out = {"Buncombe": set(), "Pickens": set()}
    for doc, refs in conn.execute("SELECT doc, shared_refs FROM listings WHERE county IN ('Buncombe','Pickens')"):
        row = shared.inflate(json.loads(doc), refs)
        pid = str(row.get("parcel_id") or "").strip()
        tier = ((row.get("raw") or {}).get("distress_stack") or {}).get("tier")
        heir = row.get("source") == HEIR
        if not pid or "'" in pid:
            continue
        if row.get("county") == "Buncombe":
            digits = re.sub(r"\D", "", pid)[:10]
            if len(digits) == 10 and (heir or (row.get("property_kind") == "land" and tier in ("HOT", "WARM"))):
                out["Buncombe"].add(digits)
        elif heir:
            out["Pickens"].add(pid)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    out: dict = {c: [] for c in FIELDS}
    pins = wanted_pins()
    with httpx.Client(timeout=60) as http:
        offset = 0
        while True:
            body = ask(http, RUTHERFORD, {"where": "1=1", "outFields": FIELDS["Rutherford"], "orderByFields": "OBJECTID",
                                          "resultOffset": str(offset), "resultRecordCount": "2000"})
            feats = body.get("features") or []
            out["Rutherford"] += [f["attributes"] for f in feats]
            offset += len(feats)
            if not feats or not body.get("exceededTransferLimit"):
                break
        for county, url, field in (("Buncombe", BUNCOMBE, "pin"), ("Pickens", PICKENS, "PIN")):
            ids = sorted(pins[county])
            for i in range(0, len(ids), 100):
                quoted = ",".join(f"'{p}'" for p in ids[i:i + 100])
                body = ask(http, url, {"where": f"{field} IN ({quoted})", "outFields": FIELDS[county]})
                if body.get("exceededTransferLimit"):
                    sys.exit(f"stopped: {county} chunk {i} over the record limit")
                out[county] += [f["attributes"] for f in body.get("features") or []]
    Path(args.out).write_text(json.dumps(out))
    print({c: len(v) for c, v in out.items()}, {c: len(v) for c, v in pins.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
