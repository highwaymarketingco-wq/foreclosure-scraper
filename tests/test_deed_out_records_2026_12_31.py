"""R24: "deed out: yes" from held records. All names are made up."""
from datetime import date

from foreclosure_scraper import land_labels as L

TODAY = date(2026, 12, 31)
HIT = {"owner": "NEWMAN PAT", "sale_date": "2026-11-02", "address": "12 SAMPLE RD"}


def row(**kw):
    base = {"owner_name": "OLDFIELD JAMIE", "source": "x.county_delinquent_tax", "raw": {},
            "parcel_id": "1", "county": "York", "state": "SC", "street_address": "12 SAMPLE RD"}
    base.update(kw)
    return base


def county(hit=HIT, tier="exact", **kw):
    return L.county_record_deed_out(row(**kw), hit, tier, today=TODAY)


def test_county_record_with_a_new_owner_and_a_recent_deed():
    got = county()
    assert got["status"] == "yes" and got["instrument"] == {"date": "2026-11-02"}
    assert "NEWMAN" not in str(got) and "OLDFIELD" not in str(got)


def test_county_record_is_not_proof():
    assert county(tier="zero_pad") is None
    assert county(source="x.liensnc") is None
    assert county(raw={"parcel_from_address": {}}) is None
    assert county(hit={**HIT, "owner": "OLDFIELD SAM"}) is None          # shared surname
    assert county(owner_name="MC DONNA LEE", hit={**HIT, "owner": "MCDONNA R"}) is None
    assert county(hit={**HIT, "sale_date": "2024-12-30"}) is None
    assert county(hit={**HIT, "sale_date": "2027-02-01"}) is None
    assert county(hit={**HIT, "sale_date": None}) is None
    assert county(hit={**HIT, "address": "14 SAMPLE RD"}) is None
    assert county(raw={"deed_chain": {"transfers": [{"date": "2026-12-01"}]}}) is None
    assert county(raw={"owner_record": {"by_source": [{"kind": "listing", "name": "PAT NEWMAN"}]}}) is None


def test_county_sale_record_needs_the_owner_as_seller():
    sale = {"sale_date": "2026-03-04", "grantor": "JAMIE OLDFIELD", "grantee": "PAT NEWMAN",
            "deed_book": "1", "deed_page": "2"}
    got = L.sales_record_deed_out(row(), [sale], today=TODAY)
    assert got["instrument"] == {"date": "2026-03-04", "book": "1", "page": "2"}
    for bad in ({"grantor": "OLDFIELD SAM"}, {"grantee": "OLDFIELD TRUST"}, {"sale_date": "2024-01-01"}):
        assert L.sales_record_deed_out(row(), [{**sale, **bad}], today=TODAY) is None


def test_deed_out_block_and_estate_rows():
    assert L.deed_out(row(), county=(HIT, "exact"), today=TODAY)["status"] == "yes"
    assert L.deed_out(row(raw={"life_event": "death"}), county=(HIT, "exact"), today=TODAY) is None
    searched = {"rod_chain": {"status": "ok", "conveyed_out_since": [], "fetched_at": "2026-12-20",
                              "owner_searched": "OLDFIELD JAMIE", "binding": {"status": "book_page"}}}
    assert L.deed_out(row(raw=searched), county=(HIT, "exact"), today=TODAY)["status"] == "no"
    later = {**HIT, "sale_date": "2026-12-28"}
    assert L.deed_out(row(raw=searched), county=(later, "exact"), today=TODAY)["status"] == "yes"


def test_a_run_without_the_county_record_keeps_the_held_yes():
    held = L.deed_out(row(), county=(HIT, "exact"), today=TODAY)
    patch = L.row_patch(row(raw={"deed_out": held, "call_ready": {"tier": "A"},
                                 "lead_tier": "HOT"}), bands={}, cutoffs={}, today=TODAY)
    assert "deed_out" not in patch
