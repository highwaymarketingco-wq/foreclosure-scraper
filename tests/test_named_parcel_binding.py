"""A verdict that records its parcel under the verifier's own key binds only to that exact parcel."""
import pytest

from foreclosure_scraper.tax_binding import record_checks_row


def _row(**kw):
    base = {"source": "counties_nc.example", "state": "NC", "county": "Mecklenburg",
            "parcel_id": "03904605", "raw": {}}
    base.update(kw)
    return base


def _rec(verifier="tax_lien_pwa_mecklenburg", **ev):
    base = {"parcel": "03904605", "county": "Mecklenburg"}
    base.update(ev)
    return {"signal": "tax_lien", "verdict": "confirmed", "verifier": verifier, "evidence": base}


def test_the_rows_own_parcel_binds():
    assert record_checks_row(_row(), _rec())
    assert record_checks_row(_row(parcel_id="039-046-05"), _rec())          # punctuation only


@pytest.mark.parametrize("row, rec", [
    (_row(parcel_id="03904606"), _rec()),                                   # another parcel
    (_row(parcel_id=None), _rec()),                                         # the row has none
    (_row(), _rec(county="Gaston")),                                        # another county's bill
    (_row(), _rec(parcel_from_resolver=True)),                              # a guessed parcel
    (_row(raw={"parcel_from_address": {"x": 1}}), _rec()),                  # guessed, no own claim
    (_row(), _rec(owner_match="different")),
    (_row(), _rec(bills_found=0)),                                          # never found on the site
    (_row(), _rec(verifier="tax_lien_ustaxdata")),                          # not a listed verifier
    (_row(), _rec(verifier="tax_lien_alamance", parid="03904605")),
    (_row(), _rec(claim_county_differs=True)),
])
def test_doubt_leaves_it_unbound(row, rec):
    assert not record_checks_row(row, rec)


def test_perquimans_and_pasquotank_keys():
    r = _row(county="Perquimans", parcel_id="2-D-82-1")
    assert record_checks_row(r, {"verifier": "tax_lien_perquimans", "evidence": {"map": "2-D-82-1"}})
    assert not record_checks_row(r, {"verifier": "tax_lien_perquimans", "evidence": {"map": "2-D-82-2"}})


def test_the_note_reads_the_late_balance_shape():
    from foreclosure_scraper.tax_binding import county_check_note
    rec = _rec(total_late_balance=4131.9, late_years_owed={"2024": 10.0, "2025": 11.0})
    assert county_check_note(rec)["detail"] == "$4,131.90 past due over 2 years"
