"""tax_lien_alamance: the property.spatialest.com/nc/alamance-tax search against real board
rows, against REAL responses captured 2026-12-01 through the real Fetcher (tests/fixtures/
verification/tax_lien_alamance.json.gz)."""
from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path

from foreclosure_scraper.verification import registry
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.verifiers import tax_lien_alamance as V

FIX = Path(__file__).parent / "fixtures" / "verification"


def _bundle() -> dict:
    with gzip.open(FIX / "tax_lien_alamance.json.gz", "rt", encoding="utf-8") as fh:
        return json.load(fh)["responses"]


RESP = _bundle()


def run(coro):
    return asyncio.run(coro)


def _row(*, state="NC", county="Alamance", owner=None, addr=None,
         years_delinquent=1, status="delinquent", **extra) -> dict:
    raw = {"tax_aging_surfaced": {"tax_year": 2026, "years_delinquent": years_delinquent,
                                  "status": status}}
    raw.update(extra)
    return {"state": state, "county": county, "owner_name": owner, "street_address": addr,
           "raw": raw}


def _check(row: dict):
    return run(V.verify(row, ReplayFetcher(RESP)))


# --------------------------------------------------------------------------- contract

def test_discovered_with_contract():
    vs = {v.name: v for v in registry.discover()}
    v = vs["tax_lien_alamance"]
    assert (v.signal, v.ttl_days, v.retry_days) == ("tax_lien", 14, 7)
    assert v.governs == V.GOVERNS


# --------------------------------------------------------------------------- applies()

def test_applies_alamance_with_aging_claim():
    assert V.applies(_row(owner="X", addr="Y"))


def test_applies_rejects_sc_and_other_county_and_no_claim():
    assert not V.applies(_row(state="SC"))
    assert not V.applies(_row(county="Guilford"))
    assert not V.applies(_row(years_delinquent=0, status="current"))


# --------------------------------------------------------------------------- verify(): confirmed, real unpaid balances

def test_confirmed_norris_large_balance_matches_board():
    row = _row(owner="NORRIS FAMILY INVESTMENTS LLC", addr="501 W Washington St")
    r = _check(row)
    assert r.verdict == "confirmed"
    assert r.evidence["parid"] == 165825
    assert r.evidence["amount_due"] == 9644.57   # real site figure, matches board's own cache


def test_confirmed_jc_construction():
    row = _row(owner="JC CONSTRUCTION LLC", addr="812 E Davis St")
    r = _check(row)
    assert r.verdict == "confirmed"
    assert r.evidence["amount_due"] == 363.4


def test_confirmed_hagerty_joined_owner_name():
    # owner_name has a "&" co-owner joiner -- _search_term() must cut it before searching
    row = _row(owner="HAGERTY MATHEW J & KRISTEN D HAGERTY", addr="2198 Hagerty Pond drive")
    r = _check(row)
    assert r.verdict == "confirmed"
    assert r.evidence["amount_due"] == 738.57


def test_confirmed_drhorton_multiple_properties_same_owner():
    # D R HORTON owns several parcels; address confirmation must pick the right one
    row = _row(owner="D R HORTON INC", addr="5007 Astra Lane")
    r = _check(row)
    assert r.verdict == "confirmed"
    assert r.evidence["amount_due"] == 190.4


def test_confirmed_graves_joined_owner_name():
    row = _row(owner="GRAVES JOHN & LISA GRAVES", addr="415 oneida st")
    r = _check(row)
    assert r.verdict == "confirmed"
    assert r.evidence["amount_due"] == 685.13


# --------------------------------------------------------------------------- verify(): stale (paid since snapshot)

def test_stale_ghs_properties_all_paid():
    # the enrichment module's own cited example (PARID 106711)
    row = _row(owner="GHS PROPERTIES LIMITED PARTNER", addr="3949 Rural Retreat Road")
    r = _check(row)
    assert r.verdict == "stale"
    assert r.evidence["reason"] == "paid_since_snapshot"
    assert r.evidence["parid"] == 106711


def test_stale_oakley_the_module_docstrings_own_example():
    # the enrichment module's own cited example (PARID 141475) -- paid since the board cached it
    row = _row(owner="OAKLEY TAYLOR & RAGAN OAKLEY", addr="2959 Mine Creek Road")
    r = _check(row)
    assert r.verdict == "stale"
    assert r.evidence["parid"] == 141475


def test_stale_wilson_excludes_bundled_personal_property():
    # PARID 103253 also carries a boat ("1994 KEY WEST"), a trailer ("1992 TRACKER SUN TRACKE")
    # and a bare-year item ("1994") all billed on the SAME parcel/account -- none of them is the
    # real estate's own tax bill, which is PAID IN FULL. Without the same_street() filter this
    # read "confirmed, $31.90" or "confirmed, $15.14" from those bundled items; must read stale.
    row = _row(owner="WILSON CHRISTOPHER ALLEN", addr="336 Sunrise Trail")
    r = _check(row)
    assert r.verdict == "stale"
    assert r.evidence["parid"] == 103253
    assert r.evidence["bills_on_parid"] == 10   # 17 raw rows on this PARID, 7 are personal property


def test_stale_mann_investments():
    row = _row(owner="MANN R & M INVESTMENTS LLC", addr="615 Chapel Hill Road")
    r = _check(row)
    assert r.verdict == "stale"
    assert r.evidence["parid"] == 122420


# --------------------------------------------------------------------------- verify(): unconfirmed

def test_unconfirmed_owner_not_found():
    row = _row(owner="ZZZNOTAREALOWNERXYZ", addr="1 Fake St")
    r = _check(row)
    assert r.verdict == "unconfirmed"
    assert r.evidence["reason"] == "owner_not_found"


def test_unconfirmed_no_owner_name():
    row = _row(owner=None, addr="336 Sunrise Trail")
    r = _check(row)
    assert r.verdict == "unconfirmed"
    assert r.evidence["reason"] == "owner_unresolvable"


def test_unconfirmed_no_street_address():
    row = _row(owner="WILSON CHRISTOPHER ALLEN", addr=None)
    r = _check(row)
    assert r.verdict == "unconfirmed"
    assert r.evidence["reason"] == "ambiguous_parid"


# --------------------------------------------------------------------------- never refuted / public evidence

def test_never_refuted_and_evidence_is_whitelisted():
    for owner, addr in (
        ("NORRIS FAMILY INVESTMENTS LLC", "501 W Washington St"),
        ("GHS PROPERTIES LIMITED PARTNER", "3949 Rural Retreat Road"),
        ("ZZZNOTAREALOWNERXYZ", "1 Fake St"),
    ):
        r = _check(_row(owner=owner, addr=addr))
        assert r.verdict != "refuted"
        assert set(r.evidence) <= set(V._KEYS)
