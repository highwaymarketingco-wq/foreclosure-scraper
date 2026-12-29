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


def test_wildfire_amount_due_is_read_and_marked_current():
    raw = {"rutherford_wildfire": {"tax_years": [2025, 2024], "years_detail": [
        {"year": 2025, "amount_due": 120.5}, {"year": 2024, "amount_due": 80}]},
        "nc_its_public_tax": {"years": [2025], "bills": [{"year": 2025, "balance": 999}]}}
    assert pv.tax_lines(dict(_rec(raw=raw), source="counties_nc.rutherford_wildfire_tax")) == [
        {"year": 2024, "amount": 80.0, "source": "counties_nc.rutherford_wildfire_tax", "current": True},
        {"year": 2025, "amount": 120.5, "source": "counties_nc.rutherford_wildfire_tax", "current": True}]


def test_union_and_ptscloud_year_lists():
    union = {"union_delinquent_tax": {"years": ["2023", "2024"], "by_year": [
        {"tax_year": "2023", "total_due": 10}, {"tax_year": "2024", "total_due": 5},
        {"tax_year": "2024", "total_due": 5}]}}
    assert [(x["year"], x["amount"]) for x in pv.tax_lines(_rec(raw=union))] == [
        (2023, 10.0), (2024, 10.0)]
    # TAX_YEAR 2026 on a bill due 9/1/2025 is the 2025 levy
    pts = {"nc_ptscloud_delinquent_tax": {"by_year": [
        {"tax_year": "2026", "bill_due_date": "9/1/2025", "bill_number": "b", "total_due": 7}]}}
    assert [(x["year"], x["amount"]) for x in pv.tax_lines(_rec(raw=pts))] == [(2025, 7.0)]


def test_grouped_stub_keeps_contact_cut_to_slim_keys():
    rec = _rec(raw={"parcel_group": "k", "owner_phone": {"phone": "1", "private": "x"},
                    "owner_mailing": {"mailing": "m"}, "vision": {}})
    raw = wa._bulk_noise_stub(rec)["raw"]
    assert raw["owner_phone"] == {"phone": "1"} and raw["owner_mailing"] == {"mailing": "m"}
    assert "vision" not in raw


def _js(expr):
    js = (ROOT / "docs" / "dashboard.js").read_text()
    body = js[js.index("function _parcelStrength"):js.index("function foldParcels")]
    body += js[js.index("function parcelCarry"):js.index("function parcelChip")]
    body += js[js.index("function parcelTaxLines"):js.index("function renderParcelRows")]
    stubs = ("const ownerPhoneBlock=(o)=>!o||!o.phone?'no_phone':o.do_not_dial?'dnd':'';"
             "const saleClock=(x,n)=>{if(!x.sale_date)return{has:false};"
             "const d=Math.floor((Date.parse(x.sale_date)-n)/864e5);"
             "return{has:true,days:d,passed:d<0}};let M=[];const parcelMembers=()=>M;")
    out = subprocess.run(["node", "-e", stubs + body + f"console.log(JSON.stringify({expr}))"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_dashboard_carries_contact_and_sale_from_hidden_rows():
    rows = [{"source": "a", "sale_date": "2020-01-01", "raw": {}},
            {"source": "b", "raw": {"owner_phone": {"phone": "555-0100"}}},
            {"source": "c", "sale_date": "2999-01-01", "raw": {"owner_mailing": {"mailing": "m"}}}]
    got = _js(f"(()=>{{const r={json.dumps(rows)};return parcelCarry(r[0],r,Date.now())}})()")
    assert got["phone"]["value"] == "555-0100" and got["phone"]["source"] == "b"
    assert got["mailing"]["value"] == "m"
    assert got["sale"]["value"] == "2999-01-01"
    # a number blocked on any row of the parcel is not carried
    rows[0]["raw"] = {"owner_phone": {"phone": "(555) 0100", "do_not_dial": True}}
    got = _js(f"(()=>{{const r={json.dumps(rows)};return parcelCarry(r[0],r,Date.now())}})()")
    assert "phone" not in got


@pytest.mark.skipif(not shutil.which("node"), reason="node not installed")
def test_dashboard_shows_wildfire_amount_over_an_older_report_figure():
    rows = [{"raw": {"parcel_tax_lines": [{"year": 2024, "amount": 300, "source": "report"},
                                          {"year": 2023, "amount": 50, "source": "report"}]}},
            {"raw": {"parcel_tax_lines": [
                {"year": 2024, "amount": 120, "source": "wildfire", "current": True}]}}]
    got = _js(f"(M={json.dumps(rows)},parcelTaxLines(M[0]))")
    assert [(t["year"], t["amount"]) for t in got] == [(2023, 50), (2024, 120)]


def test_older_wildfire_copy_on_another_source_is_not_current():
    block = {"years_detail": [{"year": 2024, "amount_due": 100.0}]}
    def row(source):
        return {"source": source, "raw": {"rutherford_wildfire": block,
                "tax_owed": {"year": 2024, "balance": 100.0}}, "state": "NC", "county": "Rutherford"}
    old = pv.tax_lines(row("counties_nc.rutherford_tax"))
    assert not any(t.get("current") for t in old)
