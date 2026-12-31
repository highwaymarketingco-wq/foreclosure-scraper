import io
import zipfile
from datetime import date

from foreclosure_scraper import publish_internal
from foreclosure_scraper import sc_county_sale_results as R
from foreclosure_scraper import sc_tax_stage as S

TODAY = date(2026, 12, 29)


def _row(entries, **kw):
    return {"state": "SC", "listing_type": "tax_lien", "source": "counties_sc.x",
            "raw": {R.RAW_KEY: R.block(entries, TODAY)}, **kw}


def test_pickens_codes_and_header_date():
    text = ("CODE # NUMBER OWNER 10-13-2026 TAX SALE PRICE\n"
            "0129 00009 4058-05-18-4879 A B $ 45,000.00 $ 1.00 $ 1.00\n"
            "BF 00063 5132-02-69-9310 C $ - $ - $ -\n"
            "PBO 00245 4175-01-06-1290 $ - $ - $ -\n")
    got = dict(R.parse_pickens(text, 2026, "u"))
    assert got["405805184879"] == {"outcome": "sold", "sale_year": 2026, "url": "u",
                                   "sale_date": "2026-10-13"}
    assert got["513202699310"]["outcome"] == "flc"
    assert got["417501061290"]["outcome"] == "pulled" and "sale_date" not in got["417501061290"]


def test_georgetown_fused_and_split_tms_are_the_same_parcel():
    sold = R.parse_georgetown_sold("PROPERTIES SOLD AT TAX SALE 11/3/2025\nX 05-0017-1140000", "u")
    assert sold == [(R.parcel_key("05-0017-114-00-00"),
                     {"outcome": "sold", "sale_year": 2025, "url": "u", "sale_date": "2025-11-03"})]
    flc = R.parse_georgetown_flc("5028 Name 01-0442-029-03-00.001 1973 Home 11/1/2021 $901.77", "u")
    assert flc[0][1]["sale_date"] == "2021-11-01"


def test_beaufort_redeemed_void_addon():
    rows = [{"PIN": "R100 000 000 0001 0000", "RedemptionDate": "46302"},
            {"PIN": "R100 000 000 0002 0000", "RedemptionDate": "",
             "Redemption Status": "ADD-ON TO PARCEL R100 000 000 0001 0000"},
            {"PIN": "R100 000 000 0003 0000", "RedemptionDate": "", "Redemption Status": "VOID"},
            {"PIN": "R100 000 000 0004 0000", "RedemptionDate": ""}]
    got = [e for _, e in R.parse_beaufort(rows, 2026, "u", sale_date=date(2026, 10, 5),
                                          redeem_by=date(2027, 10, 6))]
    assert [e["outcome"] for e in got] == ["redeemed", "redeemed", "void", "sold"]
    assert got[0]["redeemed_on"] == "2026-10-07"


def test_xlsx_rows_reads_below_the_header():
    sheet = ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
             '<row><c r="A1" t="inlineStr"><is><t>TITLE</t></is></c></row>'
             '<row><c r="A2" t="inlineStr"><is><t>PIN</t></is></c></row>'
             '<row><c r="A3" t="inlineStr"><is><t>R1</t></is></c></row></sheetData></worksheet>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)
    assert R.xlsx_rows(buf.getvalue()) == [{"PIN": "R1"}]


def test_stage_and_sold_status_from_county_lists():
    sold25 = R.entry("sold", 2025, "u", sale_date=date(2025, 11, 3))
    blk, _ = S.stage_block(_row([sold25]), TODAY)
    assert blk["stage"] == "past_redemption_unknown_sale_result" and blk["sale_date"] == "2025-11-03"
    st = S.sc_tax_sale_status([(_row([sold25])["raw"], None)], TODAY)
    assert st["status"] == "date_unknown" and st["why"] == "redemptions_not_reported"

    listed = R.entry("listed", 2026, "u", sale_date=date(2026, 12, 7))
    assert S.stage_block(_row([listed]), TODAY)[0]["stage"] == "on_sale_list_result_unknown"
    assert S.sc_tax_sale_status([(_row([listed])["raw"], None)], TODAY) is None
    # sold last year and listed again for a later sale: not "over"
    assert S.sc_tax_sale_status([(_row([sold25, listed])["raw"], None)], TODAY)["status"] == "date_unknown"

    red = R.entry("redeemed", 2025, "u", redeem_by=date(2026, 10, 7))
    assert S.stage_block(_row([red]), TODAY)[0]["stage"] == "redeemed_after_sale"
    assert S.sc_tax_sale_status([(_row([red])["raw"], None)], TODAY)["status"] == "redeemed"
    later = R.entry("sold", 2026, "u", sale_date=date(2026, 10, 5))
    assert S.sc_tax_sale_status([(_row([red, later])["raw"], None)], TODAY)["status"] == "redeemable"

    pulled = R.entry("pulled", 2026, "u")
    assert S.stage_block(_row([pulled]), TODAY)[0] is None
    undated = R.entry("sold", 2024, "u")
    assert S.stage_block(_row([undated]), TODAY)[0]["stage"] == "sold_date_unknown"


def test_pickens_forfeit_and_dash_price_are_not_sold():
    text = ("10-13-2024 TAX SALE\n"
            "196 00326 4175-01-17-5628 A B FORFEIT $ - $ -\n"
            "197 00327 4175-01-17-5629 A B FORFIET $ - $ -\n"
            "198 00328 4175-01-17-5630 A B $ - $ 10.00\n"
            "199 00329 4175-01-17-5631 A B $ 9 ,000.00 $ - $ 1.00\n")
    got = [e for _, e in R.parse_pickens(text, 2024, "u")]
    assert [e["outcome"] for e in got] == ["not_sold"] * 3 + ["sold"]
    row = _row(got[:1])
    assert S.sc_tax_sale_status([(row["raw"], None)], TODAY) is None
    assert S.county_sale_stage(row["raw"], TODAY, set()) is None


def test_over_needs_a_list_that_reports_redemptions():
    def status(e):
        return S.sc_tax_sale_status([(_row([e])["raw"], None)], TODAY)["status"]

    for outcome in ("sold", "flc"):
        assert status(R.entry(outcome, 2024, "u", sale_date=date(2024, 10, 7))) == "date_unknown"
        assert status(R.entry(outcome, 2026, "u", sale_date=date(2026, 10, 13))) == "redeemable"
    reported = R.entry("sold", 2024, "u", sale_date=date(2024, 10, 7))
    reported["redemptions_reported"] = True
    assert status(reported) == "over"
    rows = [{"PIN": "R100 000 000 0004 0000", "RedemptionDate": ""}]
    [(_, e)] = R.parse_beaufort(rows, 2025, "u", sale_date=None, redeem_by=date(2026, 10, 7))
    assert e["redemptions_reported"] is True


def test_block_is_not_published():
    raw, _ = publish_internal.scrub_raw({R.RAW_KEY: {"sales": []}, "tax_owed": 1}, internal=True)
    assert R.RAW_KEY not in raw


def test_current_presale_lists_read_parcel_numbers():
    """Invented rows in each county's printed format."""
    sale = date(2026, 11, 17)
    text = "DOE PAT 1.00 ACRES 00 11-222-333\nDOE PAT 1972 MARIETTA AD# 1 00 11-222-333.A\nPage 2"
    got = R.parse_list(text, "Williamsburg", sale, "u")
    assert [k for k, _ in got] == ["11222333", "11222333A"]
    assert got[0][1] == {"outcome": "listed", "sale_year": 2026, "url": "u", "sale_date": "2026-11-17"}
    assert R.merge(got) == {} and set(R.merge(got, 8)) == {"11222333", "11222333A"}
    assert R.suffixed_names(text, "Williamsburg") == {"11222333A": {"DOE", "PAT", "MARIETTA"}}
    assert [k for k, _ in R.parse_list("0099-00-00-001. DOE PAT .00 0 1", "Bamberg", sale, "u")] == ["00990000001"]
    assert [k for k, _ in R.parse_greenville('<a href="D.aspx?MapNumber=0001000100100">x</a>', sale, "u")] \
        == ["0001000100100"]
    grid = [["ITEM", "NAME", "X", "TMS #"], ["1", "DOE PAT", "LOT", "01110001002000"], ["2"]]
    assert [k for k, _ in R.parse_tms_column(grid, sale, "u")] == ["01110001002000"]


def test_no_date_block_has_no_sale():
    b = R.no_date_block(date(2026, 12, 30), "no county list read")
    assert b["date_status"] == "no published date" and R.entries_of({R.RAW_KEY: b}) == []


def test_plan_stages_listed_rows_and_marks_the_rest():
    """Invented board rows. A listed tax row gets the block and its stage, its own sale_date is
    left alone, and an undated sale row on no list is marked."""
    import importlib.util, json, sqlite3
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "apply_sales", Path(__file__).resolve().parents[1] / "scripts/apply_sc_county_sale_results.py")
    a = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(a)
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE listings (id INTEGER, dedupe_key TEXT, county TEXT, parcel_id TEXT, "
                "source TEXT, state TEXT, doc TEXT)")
    for i, pid in ((1, "000-00-00-001.000"), (2, "000-00-00-002.000")):
        con.execute("INSERT INTO listings VALUES (?,?,?,?,?,?,?)",
                    (i, f"k{i}", "Colleton", pid, "counties_sc.x", "SC",
                     json.dumps({"state": "SC", "listing_type": "tax_sale", "raw": {}})))
    records = {"Colleton": R.merge(R.parse_list("DOE PAT 000-00-00-001.000 LOT", "Colleton",
                                                date(2026, 12, 11), "u"))}
    patches, undo, _n, _m = a.plan(con, records, date(2026, 12, 30))
    one = patches[1]["raw"]
    assert one["sc_tax_stage"]["stage"] == "on_sale_list_result_unknown"
    assert one["sc_tax_stage"]["sale_date"] == "2026-12-11" and "sale_date" not in patches[1]
    assert patches[2]["raw"] == {R.RAW_KEY: R.no_date_block(
        date(2026, 12, 30), "not on the county's current sale list", date(2026, 12, 11))}
    assert [u["old"] for u in undo] == [{R.RAW_KEY: None, "sc_tax_stage": None}, {R.RAW_KEY: None}]
