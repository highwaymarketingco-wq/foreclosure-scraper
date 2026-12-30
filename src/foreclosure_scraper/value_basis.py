"""Which value a row's equity and ranking are priced on (owner decision 2026-12-27).

FORECLOSURE lane: after-repair value (ARV). DISTRESSED (DPA) lane: as-is value only, never ARV
(docs/DPA_LEAD_RULES.md sections 2 and 6).

"Foreclosure lane" here is the rule book's (section 1.0 items 2 and 4), not
distress_stack.lane == "foreclosure", which only means a sale within 30 days or an open upset
window. A parcel with a foreclosure stage AND a distress story is in both lanes: its distress
score stays as-is, and the ARV is carried beside it for the foreclosure side only.

COMPUTED FROM ROW FACTS ONLY. Nothing here reads a `distress_stack` an earlier pass wrote, so the
full scorer and the streaming rescore (board_dedupe_stream, which carries the same facts) agree.
The scorer decides per parcel and stamps the answer on `distress_stack.value_basis`:
"arv" (foreclosure lane only), "both" (ranked as-is, ARV shown in a foreclosure section), absent
(as-is). The dashboard reads that one field and re-derives nothing. Readers downstream of the
scorer use `reader_basis`, where the stamp can only move a row to as-is.
"""
from __future__ import annotations

from datetime import date
from typing import Any, Optional

from .sc_tax_stage import sc_tax_sale_status
from .signal_freshness import owner_names_a_death, to_date

ARV = "arv"
AS_IS = "as_is"
BOTH = "both"          # stamp only: both lanes, ranked as-is

#: listing types that are a foreclosure stage by themselves (lis_pendens is "pre-foreclosure")
STAGE_TYPES = frozenset({"foreclosure_sale", "sheriff_sale", "hoa_sale", "lis_pendens",
                         "tax_sale_overage"})
#: scored signals that put the parcel at or on the way to a sale. tax_sale is absent on purpose:
#: a standing delinquent roll emits it with no sale at all.
STAGE_SIGNALS = frozenset({"foreclosure_sale", "sheriff_sale", "hoa_sale", "lis_pendens",
                           "court_sale", "upset_bid", "tax_sale_overage"})
#: scored signals that are a distress story of their own: the parcel is (also) a DPA row
STORY_SIGNALS = frozenset({
    "tax_lien", "tax_lien_chronic", "estate_lead", "probate", "probate_notice", "probate_deed",
    "life_estate", "partition", "divorce", "divorce_notice", "code_enforcement", "condemned",
    "distressed", "distressed_condition", "helene_restricted", "helene_unsafe",
    "helene_destroyed", "lien_claim", "judgment_lien", "state_lien"})
STORY_TYPES = frozenset({"estate_lead", "probate_notice", "divorce_notice", "lien_claim", "state_lien",
                         "distressed", "elderly_disabled"})
TAX_TYPES = frozenset({"tax_sale", "tax_lien"})
#: board categories the owner decided are not leads: neither lane (distress_score.UNSCORED_CATEGORIES)
NO_LANE_CATEGORIES = frozenset({"bank_owned", "listed_for_sale", "registry_site",
                                "personal_property_bill"})


def _g(row: Any, name: str) -> Any:
    v = row.get(name) if isinstance(row, dict) else getattr(row, name, None)
    return getattr(v, "value", v)


def _raw(row: Any) -> dict:
    r = _g(row, "raw")
    return r if isinstance(r, dict) else {}


def no_lane(row: Any) -> bool:
    raw = _raw(row)
    return (raw.get("board_category") in NO_LANE_CATEGORIES or bool(raw.get("not_a_lead_reason"))
            or str(_g(row, "listing_type") or "") == "reo")


def _tax_sale_staged(row: Any, today: date, sold: Optional[dict] = None) -> bool:
    """A tax row headed to a dated sale, or sold and still redeemable. `sold` is the parcel's
    sc_tax_sale_status when the caller has it; otherwise it is read from this row's own facts."""
    if sold is None and str(_g(row, "state") or "").upper() == "SC":
        sold = sc_tax_sale_status([(_raw(row), _g(row, "redemption_deadline"), _g(row, "source"),
                                    _g(row, "sale_date"))], today)
    if sold and sold.get("status") == "redeemable":
        return True
    if str(_g(row, "listing_type") or "") not in TAX_TYPES:
        return False
    # a lien FILING date is not a sale date (distress_score.FILING_DATE_SOURCES)
    if set(str(_g(row, "source") or "").split(".")) & {"liensnc", "nc_sos_ucc"}:
        return False
    sale = to_date(_g(row, "sale_date"))
    if sale is not None and sale >= today:
        return True
    redeem = to_date(_g(row, "redemption_deadline"))
    return redeem is not None and redeem >= today and sale is not None


def _signals(row: Any, signals, today: date) -> set:
    """The signals handed in by the scorer, else the ones this row's own facts emit."""
    if signals is not None:
        return set(signals)
    if isinstance(row, dict):
        return set()
    from .distress_score import _collect          # lazy: distress_score imports this module
    return {s[0] for s in _collect(row, None, today).signals}


def foreclosure_stage(row: Any, signals=None, today: Optional[date] = None,
                      sold: Optional[dict] = None) -> bool:
    """At or headed to a mortgage foreclosure sale or a tax sale."""
    if no_lane(row):
        return False
    today = today or date.today()
    raw = _raw(row)
    lt = str(_g(row, "listing_type") or "")
    if lt in STAGE_TYPES:
        # an NC Judgment Search lien or transcript typed lis_pendens is not a suit about the property
        ec = raw.get("nc_ecourts")
        if not (lt == "lis_pendens" and isinstance(ec, dict)
                and ec.get("signal") in ("lien_claim", "judgment_lien")):
            return True
    if _tax_sale_staged(row, today, sold):
        return True
    if raw.get("court_sale_status") in ("sale_noticed", "sold_unconfirmed"):
        return True
    ub = raw.get("upset_bid")
    if isinstance(ub, dict) and ub.get("in_window") is True:
        dl = to_date(ub.get("deadline_iso"))
        if dl is None or dl >= today:
            return True
    names = _signals(row, signals, today)
    if lt == "lis_pendens":            # only the lien row gets here: its own type is not a suit
        names.discard("lis_pendens")
    return bool(names & STAGE_SIGNALS)


def distress_story(row: Any, signals=None, today: Optional[date] = None,
                   sold: Optional[dict] = None) -> bool:
    """A title, ownership or unpaid-tax fact that is not itself a foreclosure stage."""
    today = today or date.today()
    raw = _raw(row)
    lt = str(_g(row, "listing_type") or "")
    if lt in STORY_TYPES or (lt in TAX_TYPES and not _tax_sale_staged(row, today, sold)):
        return True
    if owner_names_a_death(_g(row, "owner_name")) or raw.get("heir_estate"):
        return True
    names = _signals(row, signals, today)
    if "tax_sale" in names and lt not in TAX_TYPES:
        return True                    # a tax roll on the parcel beside the foreclosure row
    return bool(names & STORY_SIGNALS)


def value_basis(row: Any, signals=None, today: Optional[date] = None) -> str:
    """'arv' only for a foreclosure-lane row with no distress story; 'as_is' otherwise."""
    if foreclosure_stage(row, signals, today) and not distress_story(row, signals, today):
        return ARV
    return AS_IS


def reader_basis(row: Any, today: Optional[date] = None) -> str:
    """value_basis for a reader of an already-scored row: the parcel's "both" stamp (a story on a
    sibling row) keeps it on as-is. The stamp never moves a row onto ARV."""
    ds = _raw(row).get("distress_stack")
    if isinstance(ds, dict) and ds.get("value_basis") == BOTH:
        return AS_IS
    return value_basis(row, None, today)
