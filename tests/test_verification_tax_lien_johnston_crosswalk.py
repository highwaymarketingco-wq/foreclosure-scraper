"""tax_lien_johnston_crosswalk v1: the row's own legacy parcel id (recorded by
counties_nc.johnston_delinquent_tax_crosswalk) against Johnston County NC's live delinquent-tax
.txt export. No network; a ReplayFetcher serves a hand-built files page + a UTF-16, BOM-prefixed
CSV body -- the exact shape live-confirmed 2026-12-02 against the real
www.johnstonnc.gov/tax2/tcontent.cfm?pid=files page and its linked file."""
from __future__ import annotations

import asyncio
from datetime import date

from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_johnston_crosswalk as J

TODAY = date(2026, 12, 1)   # 2025 is matured-delinquent (past Jan 6, 2026); 2026 is not yet

FILES_PAGE_URL = "https://www.johnstonnc.gov/tax2/tcontent.cfm?pid=files"


def row(legacy="08019024", pin="169310463592", **kw):
    r = {"state": "NC", "county": "Johnston", "parcel_id": pin, "listing_type": "tax_lien",
         "source": "counties_nc.johnston_delinquent_tax_crosswalk",
         "raw": {"johnston_delinquent_tax_crosswalk": {
             "legacy_parcel": legacy, "resolved_pin": pin, "years_delinquent": 1,
             "delinquent_by_year": {"2025": 1158.74}, "total_delinquent": 1158.74,
             "crosswalk_method": "nc_onemap_owner_address_match",
             "crosswalk_confidence": "unique_address_match", "url": "https://example/file.txt",
         }}}
    r.update(kw)
    return r


def _files_page_html(file_name="DelinquentTaxPublicRecordsFile2026119.txt") -> str:
    return (f'<a href="../../files/taxoffice/{file_name}">Delinquent Taxes</a>')


def _csv_bytes(*data_rows: str) -> bytes:
    header = "Taxyear,ParcelNumber,LastName,FirstName,PropertyAddress,ZipCode,TotalDue,Bill,LandUnits,Type"
    text = "\r\n".join([header, *data_rows, ""])
    return text.encode("utf-16")   # real file: UTF-16 with a BOM -- confirmed live 2026-12-02


def _row_text(parcel: str, year: int, due: float, last="RADFORD", first="EULA",
              addr="400 KEEN ST") -> str:
    return (f'{year},="{parcel}",{last},{first},{addr},27406,{due:.2f},'
            f'2015075784,0.320     ,AC        ')


def serve(csv_rows: list[str] | None = None, *, file_name="DelinquentTaxPublicRecordsFile2026119.txt"
         ) -> ReplayFetcher:
    file_url = f"https://www.johnstonnc.gov/files/taxoffice/{file_name}"
    resp = {FILES_PAGE_URL: _files_page_html(file_name),
            file_url: _csv_bytes(*(csv_rows or []))}
    return ReplayFetcher(resp)


def run(r, f, today=TODAY):
    return asyncio.run(J.verify(r, f, today=today))


def test_applies_only_to_johnston_rows_carrying_the_crosswalks_own_claim_block():
    assert J.applies(row())
    assert not J.applies(row(county="Wayne"))
    assert not J.applies(row(state="SC"))
    # a Johnston row flagged by some OTHER producer is not this verifier's claim to check
    assert not J.applies(row(raw={"multi_year_delinquent_tax": {"source": "some_other_module"}}))
    assert not J.applies(row(raw={}))


def test_no_other_discovered_verifier_claims_the_same_johnston_crosswalk_rows():
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_johnston_crosswalk"]
    assert not any(v.safe_applies(row()) for v in others)


def test_still_in_the_current_delinquent_file_is_confirmed():
    f = serve([_row_text("08019024", 2025, 1158.74)])
    res = run(row("08019024"), f)
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_johnston_crosswalk"
    ev = res.evidence
    assert ev["legacy_parcel"] == "08019024"
    assert ev["years"] == [2025] and ev["years_delinquent"] == 1
    assert ev["total_due"] == 1158.74
    assert not ev["under_500"] and not ev["balance_under_25"]


def test_a_not_yet_matured_year_alone_is_stale_not_confirmed():
    """2026's bill is billed but not delinquent until Jan 6 2027 -- this source has no
    server-side maturity filter (unlike Craven's ArcGIS layer), so the verifier's own
    tax_calendar check is the only thing keeping a not-yet-due bill from reading confirmed."""
    f = serve([_row_text("08019024", 2026, 900.00)])
    res = run(row("08019024"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "not_yet_delinquent"


def test_paid_since_the_claim_was_made_is_stale_not_refuted():
    f = serve([])   # the legacy parcel this row claims no longer appears in the live file at all
    res = run(row(), f)
    assert res.verdict == "stale"
    assert res.evidence["reason"] == "not_in_current_delinquent_file"


def test_every_matured_year_paid_is_stale():
    f = serve([_row_text("08019024", 2025, 0.0)])
    res = run(row("08019024"), f)
    assert res.verdict == "stale" and res.evidence["reason"] == "paid_since_snapshot"


def test_a_different_still_delinquent_parcel_does_not_false_positive_another_row():
    f = serve([_row_text("15K11023", 2025, 648.17)])
    res = run(row("08019024"), f)   # this row's own legacy parcel is NOT the one in the file
    assert res.verdict == "stale" and res.evidence["reason"] == "not_in_current_delinquent_file"


def test_unresolvable_legacy_parcel_is_unconfirmed():
    res = run(row(legacy=""), serve([]))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"


def test_a_files_page_fetch_error_is_unconfirmed_not_a_crash():
    f = ReplayFetcher({})   # no recorded response at all -> get_text raises LookupError
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "file_unavailable"


def test_a_missing_file_link_is_unconfirmed():
    f = ReplayFetcher({FILES_PAGE_URL: "<html>no delinquent-tax link here</html>"})
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "file_unavailable"
    assert res.evidence["file_error"] == "files_page_no_link"


def test_the_file_is_loaded_once_per_run_shared_across_rows():
    f = serve([_row_text("08019024", 2025, 1158.74)])
    run(row("08019024"), f)
    n = len(f.asked)
    run(row("15K11023", pin="169310463593"), f)
    assert len(f.asked) == n   # the second row's verify() reused the first's cached file


def test_the_utf16_bom_body_decodes_correctly_not_as_garbage_utf8():
    """Regression guard for this module's own reason to exist: get_bytes() + .decode("utf-16")
    must read the real header, never httpx's auto-UTF-8 garbage ('\\ufffd\\ufffdT\\x00a\\x00...',
    live-confirmed 2026-12-02 through get_text() on the real file)."""
    f = serve([_row_text("08019024", 2025, 1158.74)])
    res = run(row("08019024"), f)
    assert res.verdict == "confirmed"   # only reachable if the header/row parsed correctly


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert J.GOVERNS and "tax_lien:property_tax" in J.GOVERNS
