"""Cross-source "amount owed" waterfall — a complete, honestly-labeled debt
figure for every foreclosure listing.

Owner ask: when one source has a gap (no judgment / amount owed), fill it
from another source rather than leaving it blank — but never misrepresent
what the number actually is.

The explicit judgment / indebtedness lives only in the full legal Notice
of Sale text (which states "principal amount of indebtedness $X"). The
list/aggregator pages we scrape carry the foreclosure OPENING BID instead,
which lenders set at or near the debt owed. So we fill a single
`amount_owed` field from the best available signal, and ALWAYS record where
it came from + a confidence, so the dashboard can show the provenance:

    raw["amount_owed"] = {
        "value": 187425.0,
        "source": "judgment" | "opening_bid" | "assessed_value" | "tax_owed",
        "label": "Judgment / indebtedness"      # human-facing
                 | "Opening bid (≈ debt owed)"
                 | "Tax-assessed value (not debt)"
                 | "Delinquent property tax owed",
        "confidence": "high" | "medium" | "low",
        "is_actual_debt": True | False,
    }

Waterfall (highest-fidelity first):
  1. judgment_amount  — explicit indebtedness parsed from notice text. HIGH. Except on a standing
                        county tax-roll row (`is_standing_tax_roll_row`): its scraper promotes the
                        roll BALANCE to judgment_amount, which is a tax bill and is labelled
                        `tax_owed` (2026-10-07: labelled `judgment`, it made equity "evidenced" and
                        put 1,458 tax-roll rows in HOT).
  2. opening_bid      — foreclosure auction opening; lender opens at the
                        debt. MEDIUM. is_actual_debt=False (it's a proxy).
  3. assessed_value / tax_value — NOT debt; only used as a last-resort
                        magnitude hint, clearly labeled. LOW.

This never invents a number and never relabels a proxy as the real debt —
it just makes the field complete and transparent.
"""
from __future__ import annotations

from typing import Optional

import structlog

from .enrichment_tax_owed import tax_not_yet_late
from .models import Listing, ListingType
from .valuation.calc import RETAIL_PRICE_SOURCES
from .verification.verifiers._tax_common import g as _g, ltype as _ltype, other_lien_listing

log = structlog.get_logger()

#: amount_owed sources that represent a DIFFERENT, often more directly relevant debt for the
#: specific lead (a mortgage judgment, or a foreclosure auction's opening bid) and must never
#: be displaced by a delinquent-TAX balance discovered later. Everything else -- missing, or a
#: non-debt proxy (assessed_value / tax_value / any one-off script's estimate) -- is fair game.
_NEVER_OVERWRITE_SOURCES = frozenset({"judgment", "opening_bid"})


#: sources whose opening_bid is the price a seller, a bank or an agency is ASKING (retail, land and
#: REO listing sites). Auction and sale-notice sources are not here: their bid is a sale figure.
ASKING_PRICE_SOURCES = frozenset(RETAIL_PRICE_SOURCES) | frozenset({
    "national.zillow_bulk", "national.zillow_foreclosures", "national.trulia",
    "national.foreclosure_dot_com", "national.propwire", "national.landsofamerica",
    "national.loopnet", "national.craigslist_fsbo", "national.crexi_multifamily",
    "national.fannie_homepath", "national.homepath_json", "national.freddie_homesteps",
    "national.hud_homestore", "national.first_citizens_reo", "national.va_acquired",
    "national.usda_properties", "reo.vrm_va_reo", "reo.usda_rd"})


def is_asking_price_row(row) -> bool:
    """The row's opening_bid is an asking price: a retail or listing source, labelled or not, or a
    row labelled listed_for_sale or bank_owned."""
    raw = _g(row, "raw")
    raw = raw if isinstance(raw, dict) else {}
    return (str(_g(row, "source") or "") in ASKING_PRICE_SOURCES or _row_type(row) == "reo"
            or raw.get("board_category") in ("listed_for_sale", "bank_owned"))


def is_asking_price_amount(row, amount_owed) -> bool:
    """raw['amount_owed'] is an asking price, never a debt: an opening_bid amount on an asking-price
    row, or one equal to a list price the row carries (a merge can put a listing's price on another
    record). A court judgment or a tax balance is not touched."""
    if not isinstance(amount_owed, dict) or amount_owed.get("source") != "opening_bid":
        return False
    if is_asking_price_row(row):
        return True
    raw = _g(row, "raw")
    raw = raw if isinstance(raw, dict) else {}
    blocks = [raw] + [raw.get(k) for k in ("homeharvest", "distressed", "craigslist")]
    return any(isinstance(b, dict) and b.get("list_price") is not None
               and _same_amount(amount_owed.get("value"), b["list_price"]) for b in blocks)


def is_standing_tax_roll_row(row) -> bool:
    """The row is a standing county property-tax delinquent ROLL entry: typed `tax_lien` by a county
    property-tax source, so its `judgment_amount` is the roll's balance (the scrapers promote the
    amount to that field, "same convention as counties_sc.horry_flc"), never a court judgment.

    A tax_lien row from a federal/state/lien-agent/court source is NOT one (the verification
    registry's own list, `_tax_common.other_lien_listing`: an SC DEW or DOR lien, an NCDOR or
    eCourts judgment, a LiensNC filing): those amounts are recorded liens and judgments and keep
    the `judgment` label. A `tax_sale` row is not one either: it is a scheduled sale or county-owned
    inventory whose amount is an opening bid, which this module labels separately. Takes a Listing
    or a board row dict.

    Measured on the 2026-10-07 pre_publish checkpoint (350,013 rows): 10,752 standing tax_lien roll
    rows carried the `judgment` label beside their own tax balance, and 1,458 of the 1,504 HOT rows
    were such rows: the label made their equity "evidenced" (a judgment is a fact about the debt,
    a tax bill is not), which opened the HOT gate for a $6.65 balance."""
    return _ltype(row) == "tax_lien" and not other_lien_listing(row)


def _set(li: Listing, value: float, source: str, label: str,
         confidence: str, is_actual_debt: bool) -> None:
    if not isinstance(li.raw, dict):
        li.raw = {}
    li.raw["amount_owed"] = {
        "value": round(float(value), 2),
        "source": source,
        "label": label,
        "confidence": confidence,
        "is_actual_debt": is_actual_debt,
    }


def enrich_amount_owed(listings: list[Listing]) -> dict[str, int]:
    """Populate raw.amount_owed from the best available signal. Returns
    per-source counts for the run summary."""
    counts = {"judgment": 0, "opening_bid": 0, "assessed_value": 0, "none": 0, "tax_owed": 0}

    for li in listings:
        # Only meaningful for distressed/foreclosure listings — a plain REO
        # or tax sale "amount owed" isn't a thing in the same sense.
        is_foreclosure = li.listing_type in (
            ListingType.FORECLOSURE_SALE,
            ListingType.LIS_PENDENS,
        )

        if li.judgment_amount and li.judgment_amount > 0:
            if is_standing_tax_roll_row(li) or (
                    not other_lien_listing(li) and tax_bill_copy(li.raw, li.judgment_amount)):
                # A tax-roll scraper puts the roll balance in judgment_amount. Label it for what it
                # is, so equity does not read a tax bill as an evidenced mortgage payoff and the
                # recorded_debt:tax verification rule can remove the credit (same label the second
                # pass, promote_tax_owed_amount_owed, gives every other tax balance).
                _set(li, li.judgment_amount, "tax_owed",
                     "Delinquent property tax owed", "high", True)
                counts["tax_owed"] += 1
            else:
                _set(li, li.judgment_amount, "judgment",
                     "Judgment / indebtedness", "high", True)
                counts["judgment"] += 1
        elif is_foreclosure and li.opening_bid and li.opening_bid > 0:
            _set(li, li.opening_bid, "opening_bid",
                 "Opening bid (≈ debt owed)", "medium", False)
            counts["opening_bid"] += 1
        elif li.assessed_value and li.assessed_value > 0:
            _set(li, li.assessed_value, "assessed_value",
                 "Tax-assessed value (not debt)", "low", False)
            counts["assessed_value"] += 1
        elif li.tax_value and li.tax_value > 0:
            _set(li, li.tax_value, "assessed_value",
                 "Tax value (not debt)", "low", False)
            counts["assessed_value"] += 1
        else:
            counts["none"] += 1

    log.info("amount_owed.done", **counts)
    return counts


_COURT_OR_LIEN_TYPES = frozenset({"foreclosure_sale", "lis_pendens", "judgment_lien", "lien_claim", "state_lien",
                                  "sheriff_sale", "auction", "hoa_sale", "upset_bid", "bankruptcy"})


def _row_type(row) -> str:
    lt = _g(row, "listing_type")
    return str(getattr(lt, "value", lt) or "")


def _same_amount(a, b) -> bool:
    try:
        return abs(float(a) - float(b)) < 0.01
    except (TypeError, ValueError):
        return False


#: tax-roll blocks a merge carries onto another row, and the fields that state their balance
_TAX_BILL_BLOCKS = ("rutherford_tax", "rutherford_wildfire", "multi_year_delinquent_tax")
_TAX_BILL_FIELDS = ("amount_owed", "total_due", "total_owed", "balance")


def tax_bill_copy(raw, amount) -> bool:
    """`amount` is, to the cent, what a county tax-roll block on the same row states. A merge puts
    the roll's balance in judgment_amount; on a bankruptcy or auction row that read as a court
    judgment and got past the tax rules (2026-12-30). A row carrying a state lien is left alone."""
    if not isinstance(raw, dict) or not amount or raw.get("sc_state_tax_lien") or raw.get("sc_dew_lien"):
        return False
    return any(_same_amount(amount, (raw.get(k) or {}).get(f))
               for k in _TAX_BILL_BLOCKS if isinstance(raw.get(k), dict) for f in _TAX_BILL_FIELDS)


def _tax_owed_promotion(raw: dict, row=None) -> Optional[dict]:
    """The promoted amount_owed dict for `raw`, or None if no promotion applies.

    Pure dict logic (no Listing needed) so it can run both over real Listing objects
    (promote_tax_owed_amount_owed, below) and directly over raw board-row dicts in a
    streaming backfill that never pays Listing.model_validate() for untouched rows --
    see scripts/backfill_tax_owed_amount_owed.py.

    `row` (optional, a Listing or a board row dict): lets the rule see the listing type and source.
    With it, a `judgment`-labelled amount on a standing county tax-roll row
    (`is_standing_tax_roll_row`) whose own record carries the tax balance is a tax balance that an
    earlier pass (an older enrich_amount_owed, or a checkpoint written before this rule) labelled
    as a court judgment: it is promoted like any other tax balance, so the equity engine and the
    scorer read its true kind. Without `row` the old rule holds (a judgment is never overwritten).
    Also with `row`: a balance whose only unpaid bill is not late yet (tax_not_yet_late, the
    current levy before its delinquent date) is not promoted as "Delinquent property tax owed";
    the scorer and lead_signals drop such an amount the same way (2026-10-07).
    """
    if not isinstance(raw, dict):
        return None
    to = raw.get("tax_owed")
    if not isinstance(to, dict):
        return None
    try:
        balance = float(to.get("balance") or 0)
    except (TypeError, ValueError):
        return None
    if balance <= 0:
        return None
    if row is not None and not other_lien_listing(row) and tax_not_yet_late(
            raw, _g(row, "state"), _g(row, "county"), _g(row, "source")):
        return None
    ao = raw.get("amount_owed")
    ao_src = ao.get("source") if isinstance(ao, dict) else None
    if ao_src in _NEVER_OVERWRITE_SOURCES:
        mislabelled_tax_roll = (ao_src == "judgment" and row is not None
                                and to.get("basis") == "own_record"
                                and is_standing_tax_roll_row(row))
        # The same mislabel on a row that is not a tax-roll row (2026-12-23, 46 rows: an estate,
        # code or registry row whose scraper put the parcel's tax balance in judgment_amount): the
        # amount EQUALS the row's own tax balance to the cent and the row is not a court or lien
        # filing, so there is no judgment for it to be.
        same_as_balance = (ao_src == "judgment" and row is not None and to.get("basis") == "own_record"
                           and _same_amount(ao.get("value"), balance)
                           and _row_type(row) not in _COURT_OR_LIEN_TYPES and not other_lien_listing(row))
        copied = (ao_src == "judgment" and row is not None and not other_lien_listing(row)
                  and tax_bill_copy(raw, ao.get("value")))
        if not (mislabelled_tax_roll or same_as_balance or copied):
            return None
    # Idempotent: a row already correctly promoted (source == "tax_owed", same value) would
    # produce the identical dict again, so re-running this pass is always safe.
    # own_record: the county's record for THIS parcel; county_site_verified: the county's own site,
    # read for this parcel by a confirmed verification (tax_binding.restore_verified_tax)
    confidence = "high" if to.get("basis") in ("own_record", "county_site_verified") else "medium"
    return {
        "value": round(balance, 2),
        "source": "tax_owed",
        "label": "Delinquent property tax owed",
        "confidence": confidence,
        "is_actual_debt": True,
    }


def promote_tax_owed_amount_owed(listings: list[Listing]) -> dict[str, int]:
    """Second waterfall pass: promote raw['amount_owed'] once raw['tax_owed'] exists.

    enrich_amount_owed() (above) runs BEFORE enrich_tax_owed() in main.py's pipeline
    (tax_owed depends on the resolver having run first, per that call site's own
    comment), so its waterfall can only ever see judgment_amount / opening_bid /
    assessed_value / tax_value on the Listing itself -- never the authoritative,
    county-stated delinquent-tax balance enrich_tax_owed normalizes into raw['tax_owed']
    a few enrichment steps later. That balance comes from a REAL county record (the
    qPayBill delinquent roll, nc_ptscloud, Pickens's own delinquent-parcels list, SC
    Catalis, etc.) -- it is not a proxy, and treating it as one (or dropping it
    entirely) is exactly the "proxy value confused with / instead of a real debt
    amount" defect this field exists to prevent.

    Measured live on the 2026-09-29 board (219,530 rows): 88,959 rows carried a real
    raw['tax_owed'].balance, and only 628 of them (0.7%) showed it as amount_owed --
    the other 88,331 showed either nothing (35,694) or a mislabeled, is_actual_debt=
    False assessed-value proxy (33,576+) despite the real number sitting one raw key
    over, unused. counties_sc.qpaybill_delinquent_roll alone (31,231 rows, ALL of them
    carrying a real balance) had only 36 rows correctly surfaced.

    Run this AFTER enrich_tax_owed(). Never overwrites a judgment- or opening_bid-
    sourced amount_owed (_NEVER_OVERWRITE_SOURCES) -- a different, and often more
    directly relevant, debt for that specific lead (e.g. a mortgage judgment
    cross-referenced onto a lead that also happens to carry a delinquent tax balance);
    promotes everything else -- missing, or an assessed-value/tax-value/any other
    non-debt proxy -- to the real tax-owed figure. Confidence is 'high' when
    tax_owed's own basis is 'own_record' (the county's own record for THIS parcel)
    and 'medium' when it arrived by 'parcel_cross_ref' (inherited from a different
    lead the resolver pinned to the same parcel).
    """
    counts = {"promoted": 0, "unchanged": 0, "relabelled_judgment": 0}
    for li in listings:
        if not isinstance(li.raw, dict):
            counts["unchanged"] += 1
            continue
        new_ao = _tax_owed_promotion(li.raw, li)
        if new_ao is None:
            counts["unchanged"] += 1
            continue
        old_ao = li.raw.get("amount_owed")
        if isinstance(old_ao, dict) and old_ao.get("source") == "judgment":
            counts["relabelled_judgment"] += 1      # a tax-roll balance that carried the judgment label
        li.raw["amount_owed"] = new_ao
        counts["promoted"] += 1

    log.info("amount_owed.tax_owed_promotion.done", **counts)
    return counts
