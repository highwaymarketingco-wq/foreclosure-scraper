import json
import shutil
import subprocess
from pathlib import Path

import pytest

from foreclosure_scraper import parcel_view as pv
from foreclosure_scraper import web_artifact as wa

ROOT = Path(__file__).resolve().parent.parent


def _rec(source="s.a", street="10 OAK ST", pid="1234-56-7890", raw=None):
    return {"source": source, "state": "NC", "county": "Wake County", "parcel_id": pid,
            "street_address": street, "raw": raw if raw is not None else {}}


def _groups(*recs):
    return pv.groupable_keys((pv.rec_key(r), r.get("street_address")) for r in recs)


def test_same_parcel_two_spellings_groups_and_nothing_is_dropped():
    a, b = _rec(), _rec(source="s.b", pid="1234567890", street=None)
    groups = _groups(a, b)
    pv.stamp(a, groups)
    pv.stamp(b, groups)
    assert a["raw"]["parcel_group"] == b["raw"]["parcel_group"] == "NC|wake|1234567890"


@pytest.mark.parametrize("other", [
    _rec(street="12 OAK ST"),                     # two real house numbers
    _rec(street="10 OAK ST UNIT 2"),              # a unit is its own row
    _rec(pid="999"),                              # id too short to trust
    _rec(raw={"parcel_from_geo": {"lat": 1, "lng": 2}, "geo_imprecise": "county_centroid"}),
])
def test_untrusted_cases_do_not_group(other):
    assert _groups(_rec(), other) == frozenset()


def test_singleton_loses_a_stale_stamp():
    r = _rec(raw={"parcel_group": "old", "parcel_tax_lines": [1]})
    pv.stamp(r, frozenset())
    assert r["raw"] == {}


def test_tax_lines_per_year_with_amounts():
    r = _rec(raw={"nc_its_public_tax": {"years": [2024, 2025], "bills": [
        {"year": 2025, "bill": "1", "balance": 10.5}, {"year": 2024, "bill": "2", "balance": 3}]}})
    assert pv.tax_lines(r) == [{"year": 2024, "amount": 3.0, "source": "s.a"},
                               {"year": 2025, "amount": 10.5, "source": "s.a"}]


def test_slim_keeps_the_group_on_full_rows_and_bulk_stubs():
    rec = _rec(raw={"parcel_group": "k", "parcel_tax_lines": []})
    assert wa._project_slim_record(rec)["raw"]["parcel_group"] == "k"
    assert wa._bulk_noise_stub(rec)["raw"]["parcel_group"] == "k"
    assert "raw" not in wa._bulk_noise_stub(_rec())


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_dashboard_keeps_the_strongest_row_per_parcel():
    js = (ROOT / "docs" / "dashboard.js").read_text()
    body = js[js.index("function _parcelStrength"):js.index("function foldParcels")]
    rows = [{"id": 1, "raw": {"parcel_group": "k", "distress_stack": {"tier": "COLD"}}},
            {"id": 2, "raw": {}},
            {"id": 3, "raw": {"parcel_group": "k", "distress_stack": {"tier": "HOT"}}}]
    out = subprocess.run(
        ["node", "-e", body + f"console.log(JSON.stringify(onePerParcel({json.dumps(rows)}).map(x=>x.id)))"],
        capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [2, 3]


def test_database_prepass_finds_the_shared_parcel(tmp_path):
    import sqlite3
    from foreclosure_scraper import board_db

    conn = sqlite3.connect(tmp_path / "b.db")
    conn.execute("CREATE TABLE listings (id INTEGER PRIMARY KEY, state, county, parcel_id, doc)")
    for i, r in enumerate([_rec(), _rec(source="s.b", pid="1234567890"), _rec(pid="7777-77-0001")]):
        conn.execute("INSERT INTO listings VALUES (?,?,?,?,?)",
                     (i, r["state"], r["county"], r["parcel_id"], json.dumps(r)))
    assert board_db._parcel_groups(conn) == frozenset({"NC|wake|1234567890"})
