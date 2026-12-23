"""A tax balance is not labelled "judgment" on a row that is not a court or lien filing
(2026-12-23: 46 estate, code and registry rows carried the parcel's tax balance under that label,
so the paid-verdict rule could not see it)."""
from foreclosure_scraper.enrichment_amount_owed import promote_tax_owed_amount_owed
from foreclosure_scraper.models import Listing


def row(amount, listing_type="estate_lead", balance=1246.77, basis="own_record",
        source="counties_nc.nc_heir_estate_parcels"):
    return Listing(source=source, source_url="https://example.test/p", listing_type=listing_type,
                   state="NC", county="Buncombe", parcel_id="9647949993", owner_name="DOE JANE HEIRS",
                   raw={"tax_owed": {"balance": balance, "kind": "delinquent_tax", "year": 2024, "basis": basis},
                        "amount_owed": {"value": amount, "source": "judgment",
                                        "label": "Judgment / indebtedness", "is_actual_debt": True}})


def label(li):
    promote_tax_owed_amount_owed([li])
    return li.raw["amount_owed"]["source"]


def test_an_amount_equal_to_the_rows_own_tax_balance_is_relabelled_tax():
    li = row(1246.77)
    assert label(li) == "tax_owed" and li.raw["amount_owed"]["label"] == "Delinquent property tax owed"


def test_a_different_amount_or_a_court_row_or_a_borrowed_balance_keeps_the_judgment_label():
    assert label(row(431.36)) == "judgment"                                   # not the balance
    assert label(row(1246.77, listing_type="lis_pendens")) == "judgment"      # a real filing
    assert label(row(1246.77, listing_type="foreclosure_sale")) == "judgment"
    assert label(row(1246.77, basis="parcel_cross_ref")) == "judgment"        # another row's balance
