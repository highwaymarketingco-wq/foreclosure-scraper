"""Unit tests for the Burke/Cleveland Sturgis/Avalon Wildfire reader (counties_nc.
avalon_burke_cleveland_tax). Same real fixture as the Rutherford sibling
(tests/fixtures/rutherford_wildfire_records_page1.json, a genuine captured payload) --
these tests exercise the parts that differ from Rutherford's own tests: two counties
instead of one, and real payment-history extraction instead of a boolean.

No network: ENABLED defaults False (BURKE_CLEVELAND_WILDFIRE_TAX unset), so fetch()
itself is covered only for that off-by-default guard; the parse logic is exercised
directly against fixture records, the same way the Rutherford tests do.
"""
import copy
import json
from pathlib import Path

from foreclosure_scraper.scrapers.counties_nc import avalon_burke_cleveland_tax as m

FIX = Path(__file__).parent / "fixtures"
_RECORDS = json.loads((FIX / "rutherford_wildfire_records_page1.json").read_text())["Records"]


def _rec(**overrides):
    r = copy.deepcopy(_RECORDS[0])
    r.update(overrides)
    return r


# --------------------------------------------------------------------------- #
# off by default
# --------------------------------------------------------------------------- #

def test_disabled_by_default():
    assert m.ENABLED is False


# --------------------------------------------------------------------------- #
# records -> listings: county is parametrized, not hardcoded
# --------------------------------------------------------------------------- #

def test_records_to_listings_tags_the_given_county():
    out = m._records_to_listings(_RECORDS, "Burke", "u", "counties_nc.burke_wildfire_tax")
    assert out
    assert all(li.county == "Burke" for li in out)
    assert all(li.state == "NC" for li in out)
    assert out[0].raw["avalon_wildfire"]["county"] == "Burke"


def test_same_records_different_county_label():
    burke = m._records_to_listings(_RECORDS, "Burke", "u", "s")
    cleveland = m._records_to_listings(_RECORDS, "Cleveland", "u", "s")
    assert burke[0].county == "Burke"
    assert cleveland[0].county == "Cleveland"
    # same underlying bills, same parcel/amount shape either way
    assert burke[0].parcel_id == cleveland[0].parcel_id
    assert burke[0].judgment_amount == cleveland[0].judgment_amount


def test_amount_owed_reaches_tax_owed_via_the_generic_pass():
    """avalon_wildfire has no entry in enrichment_tax_owed._SOURCES on purpose (Pass B's
    generic scan already covers it: the slug contains 'tax' and amount_owed is a
    _GENERIC_KEYS member) -- this is the behavior that reliance is on, not a round-trip
    through the real board pipeline."""
    from foreclosure_scraper.enrichment_tax_owed import _GENERIC_KEYS
    assert "amount_owed" in _GENERIC_KEYS


def test_abstracttype_rei_is_real_estate():
    assert m._is_real_estate(_rec(AbstractType="REI")) is True


def test_abstracttype_bus_is_excluded_even_with_a_parcel_number():
    assert m._is_real_estate(_rec(AbstractType="BUS", ParcelNumber="12345")) is False


def test_abstracttype_absent_falls_back_to_real_estate_confirmed_live_cleveland_2026_12_22():
    """Cleveland's own deployment never sets AbstractType at all (confirmed live: 985 of 985
    sampled records had AbstractType=None), yet 26% of its sampled records carried a real
    ParcelNumber and a real street SitusAddress ("6009 DEEP GREEN DR") -- a plain AbstractType
    -ignorant REI-only filter dropped every single one, so a real, non-empty, HTTP-200 sweep
    produced 0 parcels. _is_real_estate() must treat a missing AbstractType as "don't know,"
    not "not real estate" -- the caller's own ParcelNumber-non-empty check is what actually
    separates this from personal property (empty ParcelNumber, a tag/schedule-shaped
    SitusAddress like "1999 OAKWOOD / 00028 00070")."""
    assert m._is_real_estate(_rec(AbstractType=None, ParcelNumber="62034")) is True
    assert m._is_real_estate(_rec(AbstractType="", ParcelNumber="")) is True  # caller still gates on parcel


def test_cleveland_style_records_with_no_abstracttype_still_become_listings():
    recs = [_rec(AbstractType=None, ParcelNumber="62034", BillYear=2024),
            _rec(AbstractType=None, ParcelNumber="", BillYear=2024, IDHash="PERSONAL-PROP")]
    out = m._records_to_listings(recs, "Cleveland", "u", "counties_nc.cleveland_wildfire_tax")
    assert len(out) == 1
    assert out[0].parcel_id == "62034"


def test_cleveland_sentinel_amount_excluded_from_owed_total():
    """Confirmed live 2026-12-22 from a real Cleveland sweep: when this vendor's balance
    calc can't produce a real figure, AmountDue comes back as exactly 999999999.99 (paired
    with SitusAddress "> CONTACT COUNTY FOR BALANCE <") -- not a real bill. One sweep summed
    17 such records into a county total of $17.0 BILLION before this guard (shared via
    rutherford_wildfire_tax._owed_money) existed."""
    rec = _rec(AbstractType=None, ParcelNumber="8817-SENTINEL")
    rec["Values"]["AmountDue"] = 999999999.99
    out = m._records_to_listings([rec], "Cleveland", "u", "s")
    assert not any(li.parcel_id == "8817-SENTINEL" for li in out)


def test_cleveland_caveat_needs_no_special_case_two_bills_one_year():
    """Cleveland can carry two bills in one year (Hermes's own finding) -- the aggregator
    must sum both, not overwrite."""
    a = _rec(ParcelNumber="999999", BillYear=2024)
    b = _rec(ParcelNumber="999999", BillYear=2024, IDHash="SECOND-BILL-SAME-YEAR",
             Bill="0000099999-2024-2024-0000-00")
    b["Values"] = dict(a["Values"], AmountDue=500.0)
    out = m._records_to_listings([a, b], "Cleveland", "u", "s")
    assert len(out) == 1
    yd = out[0].raw["avalon_wildfire"]["years_detail"][0]
    assert yd["year"] == 2024
    assert yd["amount_due"] == round(a["Values"]["AmountDue"] + 500.0, 2)


# --------------------------------------------------------------------------- #
# payment history -- the actual new ask
# --------------------------------------------------------------------------- #

def test_no_payment_signal_on_a_fully_unpaid_bill():
    """The one real fixture record is fully unpaid: Payment.Date/PayerName are null,
    FilePaymentHistory and Payment.PaymentLog are both {} -- no entry should be fabricated."""
    rec = _RECORDS[0]
    assert rec["Payment"]["PayerName"] is None
    assert m._payment_entries(rec) == []


def test_direct_payment_field_is_read_when_populated():
    """Payment.Date/PayerName/Amount sit directly on the bill record (confirmed real field
    names, just null on the one fixture) -- a partial payment on an otherwise-unpaid bill
    should surface here without needing FilePaymentHistory/PaymentLog populated at all."""
    rec = _rec()
    rec["Payment"] = dict(rec["Payment"], Date="2026-03-14", PayerName="JANE SMITH",
                          Amount=250.0, Status="Unpaid")
    entries = m._payment_entries(rec)
    assert entries == [{"date": "2026-03-14", "payer": "JANE SMITH", "amount": 250.0}]


def test_payment_log_as_a_bare_list_is_read():
    rec = _rec()
    rec["Payment"] = dict(rec["Payment"], PaymentLog=[
        {"Date": "2025-01-10", "PayerName": "JOHN DOE", "Amount": 100.0},
        {"Date": "2025-06-01", "PayerName": "JOHN DOE", "Amount": 100.0},
    ])
    entries = m._payment_entries(rec)
    assert len(entries) == 2
    assert {e["date"] for e in entries} == {"2025-01-10", "2025-06-01"}


def test_payment_log_as_a_dict_with_a_nested_list_is_read():
    rec = _rec()
    rec["Payment"] = dict(rec["Payment"], PaymentLog={
        "Payments": [{"PaymentDate": "2025-02-02", "Payer": "ESTATE OF SMITH", "Total": 75.0}],
    })
    entries = m._payment_entries(rec)
    assert entries == [{"date": "2025-02-02", "payer": "ESTATE OF SMITH", "amount": 75.0}]


def test_file_payment_history_as_a_single_dict_entry_is_read():
    rec = _rec(FilePaymentHistory={"TransDate": "2025-05-05", "ReceivedFrom": "ACME TITLE CO"})
    entries = m._payment_entries(rec)
    assert entries == [{"date": "2025-05-05", "payer": "ACME TITLE CO", "amount": None}]


def test_file_payment_history_real_shape_id_keyed_dict_confirmed_live_burke_2026_12_22():
    """The real shape Burke actually returns: a dict keyed by an opaque PaymentKey id,
    each value one payment. Payment.PayerName stayed null on this exact record even
    though a real payment was made -- the payer's name only exists in FilePaymentHistory,
    which is why both are read, not just the direct Payment fields."""
    rec = _rec()
    rec["Payment"] = dict(rec["Payment"], Date="2026-02-09T00:00:00", Amount=76.69,
                          PayerName=None, Status="Unpaid")
    rec["FilePaymentHistory"] = {
        "4754488": {
            "CountyCode": "BURKE", "BillKey": 3529853, "PaymentKey": 4754488,
            "TransactionGroupNumber": 19326298, "TransactionCreateDate": "02092026 12:32:25",
            "PaidBy": "L&D RESTAURANT GROUP OF BOONE LLC", "PaidAmount": 76.69,
            "TransactionType": "PAYMENT", "TransactionStatus": "PROCESSED",
            "CheckNumber": "80821302", "ProcessedBy": "HUTCHINS, DAWN",
        }
    }
    entries = m._payment_entries(rec)
    assert {"date": "2026-02-09T00:00:00", "payer": None, "amount": 76.69} in entries
    # The FilePaymentHistory date is in the vendor's MMDDYYYY HH:MM:SS shape and is
    # normalized to an ISO date (see _entry_from_dict) so payments sort correctly across a
    # month/year boundary -- the direct Payment.Date entry above is a different shape and is
    # left as the feed wrote it.
    assert {"date": "2026-02-09", "payer": "L&D RESTAURANT GROUP OF BOONE LLC",
            "amount": 76.69} in entries
    assert len(entries) == 2


def test_an_entry_with_neither_date_nor_payer_is_dropped_not_fabricated():
    rec = _rec()
    rec["Payment"] = dict(rec["Payment"], PaymentLog=[{"SomeUnknownField": "x"}])
    assert m._payment_entries(rec) == []


def test_exact_duplicate_between_direct_payment_and_log_is_not_double_counted():
    rec = _rec()
    rec["Payment"] = dict(rec["Payment"], Date="2026-01-01", PayerName="A B", Amount=10.0,
                          PaymentLog=[{"Date": "2026-01-01", "PayerName": "A B", "Amount": 10.0}])
    assert len(m._payment_entries(rec)) == 1


def test_has_payment_history_and_payments_land_in_the_raw_block():
    rec = _rec(ParcelNumber="555555")
    rec["Payment"] = dict(rec["Payment"], Date="2026-03-14", PayerName="JANE SMITH", Amount=250.0)
    out = m._records_to_listings([rec], "Burke", "u", "s")
    blk = out[0].raw["avalon_wildfire"]
    assert blk["has_payment_history"] is True
    assert blk["payments"] == [{"date": "2026-03-14", "payer": "JANE SMITH", "amount": 250.0}]
    # DPA_LEAD_RULES.md section 7's "last tax payment date, amount and payer name", read off
    # the same payments list -- same field names rutherford_wildfire_tax.py uses.
    assert blk["last_payment_date"] == "2026-03-14"
    assert blk["last_payment_amount"] == 250.0
    assert blk["last_payment_payer"] == "JANE SMITH"


def test_last_payment_fields_pick_the_latest_of_several_payments():
    rec = _rec(ParcelNumber="555556")
    rec["FilePaymentHistory"] = {
        "1": {"PaidBy": "EUROMARKET DESIGNS INC", "PaidAmount": 191.65,
              "TransactionCreateDate": "09152026 14:00:49"},
        "2": {"PaidBy": "EUROMARKET DESIGNS INC", "PaidAmount": 139.09,
              "TransactionCreateDate": "09282026 15:05:05"},
    }
    out = m._records_to_listings([rec], "Burke", "u", "s")
    blk = out[0].raw["avalon_wildfire"]
    assert blk["last_payment_date"] == "2026-09-28"
    assert blk["last_payment_amount"] == 139.09
    assert blk["last_payment_payer"] == "EUROMARKET DESIGNS INC"


def test_has_payment_history_false_when_no_real_payment_named():
    out = m._records_to_listings(_RECORDS, "Burke", "u", "s")
    blk = out[0].raw["avalon_wildfire"]
    assert blk["has_payment_history"] is False
    assert blk["payments"] == []


# --------------------------------------------------------------------------- #
# Cleveland personal-property-tag fault (2026-12-23) -- AbstractType is always
# empty for Cleveland, so _is_real_estate's REI check can't gate personal-property
# bills the way it does for Burke; the fix inspects SitusAddress.Line1 instead.
# Fixture is a genuine stored response (data/avalon_cleveland_wildfire_bills.jsonl,
# captured live 2026-12-08), not a fabricated shape: parcel 30538 carries two real
# bills, same owner, same parcel number -- one for the land ("2736 LOUISE DR"),
# one for the mobile home on it ("1983 FLEETWOOD / 00014 00070").
# --------------------------------------------------------------------------- #

_MIXED_RECORDS = json.loads(
    (FIX / "cleveland_mixed_real_and_personal_property_bills.json").read_text()
)["Records"]


def test_looks_like_personal_property_tag():
    assert m._looks_like_personal_property_tag("1983 FLEETWOOD / 00014 00070") is True
    assert m._looks_like_personal_property_tag("2736 LOUISE DR") is False
    assert m._looks_like_personal_property_tag(None) is False
    # a real house number that happens to look year-shaped must not be excluded
    assert m._looks_like_personal_property_tag("1987 ROCK SPRINGS RD") is False


def test_cleveland_personal_property_bill_excluded_from_aggregate():
    """The mobile-home bill (AmountDue=146.01) must not reach Cleveland's parcel
    aggregate at all -- confirmed live 2026-12-23: before this fix, both bills summed
    into one tax_owed (328.61), and whichever bill the aggregator visited last won
    owner/situs for the whole parcel."""
    out = m._records_to_listings(_MIXED_RECORDS, "Cleveland", "u", "counties_nc.cleveland_wildfire_tax")
    assert len(out) == 1
    blk = out[0].raw["avalon_wildfire"]
    assert blk["amount_owed"] == 182.6
    assert "LOUISE" in blk["situs_raw"]


def test_burke_unaffected_same_records_different_county():
    """Burke sets a real AbstractType so it never reaches the Cleveland-only branch --
    same two records, parametrized as Burke, must behave as before this fix (both
    summed, since AbstractType is empty here too and Burke's own real data always
    carries a real AbstractType in production; this just proves the county gate)."""
    out = m._records_to_listings(_MIXED_RECORDS, "Burke", "u", "counties_nc.burke_wildfire_tax")
    assert len(out) == 1
    assert out[0].raw["avalon_wildfire"]["amount_owed"] == 328.61
