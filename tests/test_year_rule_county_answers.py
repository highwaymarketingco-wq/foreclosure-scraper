"""Review blockers on the year rule (2026-12-27): a verdict also removes a held tax signal, county
answers establish the unpaid years, and every heir or estate fact exempts. Invented names only."""
from datetime import date
from pathlib import Path

import pytest

from foreclosure_scraper import distress_score as S
from foreclosure_scraper.models import Listing, ListingType

TODAY = date(2026, 12, 27)
NOPE = Path("/nonexistent/listings.json")


def li(lt=ListingType.TAX_LIEN, raw=None, **kw):
    base = dict(source="counties_nc.nc_tax_lien_ads", source_url="u", listing_type=lt, state="NC",
                county="Gaston", parcel_id="P1", street_address="1 Test Rd",
                raw=raw if raw is not None else {})
    base.update(kw)
    return Listing(**base)


def tax(**extra):
    return {"tax_owed": {"balance": 2500.0}, **extra}


def verdict(word, checked="2026-12-20T00:00:00Z", expires="2027-01-19T00:00:00Z", **evidence):
    return {"signal": "tax_lien", "verdict": word, "checked_at": checked, "expires_at": expires,
            "verifier": "tax_lien_itsnet", "evidence": evidence,
            "governs": ["tax_lien:property_tax", "tax_sale:property_tax", "tax_lien_chronic",
                        "recorded_debt:tax"]}


def stack(*rows):
    return S._score_group(list(rows), {}, TODAY)


def counted(ds):
    return "tax_lien" in ds["signals"]


# ---- 1. a refuted or stale verdict removes the held tax signal too ---------------------------

@pytest.mark.parametrize("word", ["stale", "refuted"])
@pytest.mark.parametrize("beside", [{"owner_name": "DOE JOHN HEIRS"},
                                    {"raw_extra": {"relationship_signal": {"kind": "probate"}}}])
def test_a_paid_bill_is_not_added_back_by_the_exemption(word, beside):
    raw = tax(verification=[verdict(word)], **beside.get("raw_extra", {}))
    row = li(raw=raw, owner_name=beside.get("owner_name"))
    ds = stack(row)
    assert not {"tax_lien", "recorded_debt"} & set(ds["signals"])
    S.score_board([row], previous_path=NOPE, today=TODAY)
    assert row.raw["distress_stack"]["tier"] == "COLD"


# ---- 2. county answers ------------------------------------------------------------------------

def test_a_confirmed_verdict_with_two_late_years_establishes_them():
    row = li(raw=tax(verification=[verdict("confirmed", late_years_owed={"2024": 49.5, "2025": 45.7})]))
    assert S.tax_years_standing(row, TODAY) == ("2_to_4_years", 2)
    assert counted(stack(row))
    other = li(ListingType.UNKNOWN, raw=row.raw)
    assert S._county_tax_years(other, TODAY) == "established"


def test_an_expired_verdict_is_held_for_a_recheck():
    row = li(raw=tax(verification=[verdict("confirmed", checked="2026-10-01T00:00:00Z",
                                           expires="2026-10-31T00:00:00Z",
                                           delinquent_by_year={"2024": 1.0, "2025": 1.0})]))
    ds = stack(row)
    assert not counted(ds)
    assert {S.TAX_HELD_UNKNOWN_YEARS, S.TAX_HELD_EXPIRED_CHECK} <= set(ds["held_signals"])


@pytest.mark.parametrize("block", [
    {"webtaxpay_screen": {"fetched": "2026-12-21", "matured_unpaid_years": [2022, 2023, 2024, 2025]}},
    {"multi_year_delinquent_tax": {"matured_years": [2023, 2025]}},
])
def test_screen_and_multi_year_matured_years_establish_them(block):
    row = li(raw=tax(**block))
    assert S.tax_years_standing(row, TODAY)[0] == "2_to_4_years"
    assert counted(stack(row))


def test_the_newest_county_answer_wins_when_it_shows_one_year():
    row = li(raw=tax(multi_year_delinquent_tax={"matured_years": [2024, 2025]},
                     verification=[verdict("confirmed", delinquent_by_year={"2025": 291.0})]))
    assert S.tax_years_standing(row, TODAY) == ("one_year_late", 1)
    assert not counted(stack(row))
    assert S._county_tax_years(li(ListingType.UNKNOWN, raw=row.raw), TODAY) == "one_year"


def test_a_newer_two_year_answer_beats_an_older_one_year_answer():
    row = li(raw=tax(webtaxpay_screen={"fetched": "2026-12-26", "matured_unpaid_years": [2024, 2025]},
                     verification=[verdict("confirmed", delinquent_by_year={"2025": 1.0})]))
    assert counted(stack(row))


# ---- 3. every heir or estate fact exempts ------------------------------------------------------

@pytest.mark.parametrize("kw", [
    {"raw": tax(heir_estate={"owner_of_record": "DOE JANE HEIRS"})},
    {"raw": tax(life_events=["estate_probate"])},
    {"raw": tax(life_events=["multiple_heirs"])},
    {"raw": tax(), "owner_name": "DOE JANE (HRS)"},
    {"raw": tax(), "owner_name": "DOE JANE DECEASED"},
])
def test_an_heir_or_estate_fact_exempts_from_the_year_rule(kw):
    ds = stack(li(**kw))
    assert counted(ds) and S.TAX_UNKNOWN_EXEMPT_LABEL in ds["labels"]


@pytest.mark.parametrize("name", ["HRS PROPERTY GROUP LLC", "EXAMPLE REAL ESTATE LLC", "DOE JOHN"])
def test_company_and_plain_names_are_not_a_death_fact(name):
    assert not counted(stack(li(raw=tax(), owner_name=name)))
