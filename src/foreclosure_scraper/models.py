"""Unified listing schema."""
from __future__ import annotations

import copy
import re
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, HttpUrl


# Street-suffix abbreviations used in _normalize_addr. The same street
# can appear as 'Main Street', 'Main St', 'Main St.', 'MAIN STREET' across
# sources — collapse to a canonical short form for dedupe matching.
_ADDR_SUFFIX_MAP = {
    "street": "st", "st.": "st",
    "avenue": "ave", "ave.": "ave",
    "road": "rd", "rd.": "rd",
    "drive": "dr", "dr.": "dr",
    "lane": "ln", "ln.": "ln",
    "court": "ct", "ct.": "ct",
    "boulevard": "blvd", "blvd.": "blvd",
    "highway": "hwy", "hwy.": "hwy",
    "place": "pl", "pl.": "pl",
    "circle": "cir", "cir.": "cir",
    "trail": "trl", "trl.": "trl",
    "parkway": "pkwy", "pkwy.": "pkwy",
    "terrace": "ter", "ter.": "ter",
    "way": "way",  # already short, but listed for explicitness
    "north": "n", "n.": "n",
    "south": "s", "s.": "s",
    "east": "e", "e.": "e",
    "west": "w", "w.": "w",
    "northeast": "ne", "ne.": "ne",
    "northwest": "nw", "nw.": "nw",
    "southeast": "se", "se.": "se",
    "southwest": "sw", "sw.": "sw",
}

# Unit indicators stripped from addresses before comparison — "123 Main
# St Apt 5" should match "123 Main St" since the unit isn't a separate
# parcel for foreclosure purposes (the building is foreclosed whole).
#: Trailing unit/lot designator. CAPTURED, not discarded -- see _normalize_addr.
_UNIT_RE = re.compile(
    r"\s+(?:apt|apartment|unit|suite|ste|#|lot)\.?\s*([\w-]+)\s*$",
    re.IGNORECASE,
)


_ADDR_HOUSE_NO = re.compile(r"\s*#?\s*(\d+)")


# HELD OFF 2026-12-23. When True, dedupe_key() refuses to build an address key from a road name
# with no house number. It went live with the stored keys of ~12,200 existing rows still in
# the old addr: form, so every writer that computes a row's key and patches by key got
# not_found for them (SC SoS backfill, federal prison backfill, VM3 gis attrs). Turn it on
# only together with the stored-key refresh on each machine (board_db.refresh_key_by_id).
# The signature rule in dedupe._strong_sigs and the weak-key rule in web_artifact are NOT
# held: they never change a stored key.
KEY_NEEDS_HOUSE_NUMBER = False


def addr_has_house_number(addr: str | None) -> bool:
    """An address names one property only with a real house number. A bare road name
    ("falls st", "mount vernon church rd") is shared by every lot on the road, and a
    leading 0 is a county placeholder. Measured 2026-12-22 on the board: 622 road-name
    keys held 1,643 rows, and two of them had one record's owner, phone, skip trace and
    outreach letter copied onto 26 and 15 different properties; 752 vacant-lot rows had
    absorbed about 15,500 other lots."""
    m = _ADDR_HOUSE_NO.match(addr or "")
    return bool(m) and int(m.group(1)) > 0


def record_url(base: str, *record_id) -> str:
    """source_url for a row of a source that has ONE page for every record (a county roll, a
    bulk file, a map layer): the page plus the source's own record id as a fragment, so the
    url: fallback of Listing.dedupe_key() is one key per record, not one key for the roll.
    The link still opens the page. Empty id parts are dropped; with none left the bare page
    is returned (the caller has nothing that names the record)."""
    from urllib.parse import quote
    parts = [quote(str(p).strip(), safe="") for p in record_id if p is not None and str(p).strip()]
    return f"{base}#rec={'/'.join(parts)}" if parts else base


def _normalize_addr(addr: str | None) -> str:
    """Canonical lowercase address string for dedupe. Expands suffixes (Street->st),
    NORMALISES the unit/lot designator, collapses whitespace + commas.

    THE UNIT IS PART OF THE IDENTITY, NOT NOISE. This function used to DELETE the
    trailing unit, which is right for "12 Main St Apt B" vs "12 Main St" -- the same
    property stated with and without its unit -- and catastrophic in a mobile-home park
    or a condo, where the lot number IS the property. Measured on the live board
    2026-09-11:

        '30 Dream Lot 210' .. 'Lot 213'        -> all one key 'addr:30 dream|28081'
        '505 Tilley Trail, unit 1' .. 'unit 10' -> all one key 'addr:505 tilley trl|27325'
        '6690 Lot 1' .. 'Lot 5'                 -> all one key 'addr:6690|27519'

    55 address buckets were fusing 4+ DISTINCT street addresses each, ~291 separate
    properties collapsing into single rows. Same shape as the Pinehurst parcel bug: a
    degenerate value trusted as an identity key.

    So the unit is now CANONICALISED and kept: "#1", "Unit 1" and "apt 1" all become
    "unit 1", so the same unit written three ways still merges, while unit 1 and unit 2
    never do. The cost is that a row carrying a unit no longer merges with a row lacking
    one -- that leaves a visible duplicate. Losing a real property is worse than carrying
    a duplicate, and pass 2's fuzzy address match still has a chance at those.
    """
    if not addr:
        return ""
    s = addr.strip().lower()
    # Capture the trailing unit/lot, canonicalise it, and re-append it below.
    _unit = ""
    m = _UNIT_RE.search(s)
    if m:
        _unit = re.sub(r"[^a-z0-9]", "", m.group(1))
        s = s[:m.start()]
    # Strip city/state/zip suffix if present (commas suggest these)
    if "," in s:
        s = s.split(",", 1)[0]
    # Token-level suffix expansion
    tokens = []
    for tok in s.split():
        tok_clean = tok.rstrip(".")
        tokens.append(_ADDR_SUFFIX_MAP.get(tok, _ADDR_SUFFIX_MAP.get(tok_clean, tok_clean)))
    out = " ".join(t for t in tokens if t)
    if _unit:
        out = f"{out} unit {_unit}".strip()
    return out


def _normalize_parcel(parcel: str | None) -> str:
    """Strip every non-alphanumeric char, lowercase. So
    '1234-56-7890', '1234567890', '1234-56-7890.000' all collapse to
    '1234567890' (with the trailing '000' on variants that have it —
    still close enough that the second collapse rule below catches it)."""
    if not parcel:
        return ""
    s = re.sub(r"[^a-zA-Z0-9]", "", parcel).lower()
    # A parcel identifier with NO DIGIT is not a parcel identifier, and trusting one
    # as a merge key silently deletes properties. Measured 2026-09-09: a PIN regex
    # matching the letters "pin" inside ordinary words produced parcel_id 'ehurst'
    # from "Pinehurst" and 'number' from "PIN number:", and because dedupe keyed on
    # it, 122 distinct Pinehurst properties collapsed into ONE row (also 'eville'
    # 130, 'number' 247 -- 1,913 rows across the board). Rejecting digitless values
    # here fixes the whole CLASS at the point of harm, for every source, instead of
    # per-scraper. Such a row still merges on its address signatures, so genuine
    # duplicates of it are unaffected; it just can no longer fuse strangers.
    if not any(c.isdigit() for c in s):
        return ""
    # A parcel value that is NOTHING BUT the digit '0' is a placeholder sentinel, not
    # a real identifier -- same class of defect as the digitless rejection above, just
    # one that happens to contain a digit so it slips past it. Measured 2026-12-15:
    # Spartanburg SC's own pipeline stamps raw parcel_id="0" on every property it has
    # no real parcel for, so 853 real, distinct properties (842 distinct street
    # addresses) were colliding on one key, parcel:SC:spartanburg:0, before this.
    # Rejecting it here (same fix shape as the digitless case) lets dedupe_key() fall
    # through to the address branch, which is what these rows actually have. Checked
    # board-wide (913,536 rows): no other state/county produces an all-zero-normalized
    # parcel value at any length, so this is a general rule, not a Spartanburg carve-out
    # -- it just happens to only bite Spartanburg today. Must run before the padding
    # logic below: an 11+ digit all-zero value would otherwise get shortened by that
    # rule instead of rejected, which still leaves a false non-empty "parcel".
    if set(s) == {"0"}:
        return ""
    # County GIS exports pad a base 10-digit PIN with trailing zeros out to 12 or 15 digits
    # (9678774126 -> 967877412600000). When EVERYTHING past the 10th char is zeros, the
    # 10-digit form is canonical, so the padded + bare copies collapse to one dedupe key.
    # Conservative: only strips a pure-zero pad, never significant digits.
    if len(s) > 10 and set(s[10:]) <= {"0"}:
        s = s[:10]
    elif len(s) > 10 and s.endswith("000"):   # legacy '.000' suffix on 11-13 digit variants
        s = s[:-3]
    return s


# Fields a later observation can genuinely SUPERSEDE -- unlike an identity field
# (parcel, address, owner-as-deeded), which must never flip just because two rows of
# the same property merged in an inconvenient order. 2026-12-22 (Guilford parcel 92526,
# source zacchaeus): sale_date stayed frozen at 10/19 -- the first value any scrape ever
# wrote for this row, 2026-09-15 -- through a 2026-12-16 re-scrape that genuinely read
# 10/7 off the live source, because the generic field loop below only ever asks
# "null or not", never "which read is newer": once a volatile fact is set once, a
# later DIFFERING value from the same source could never win, only a later NULL could
# lose to it. Confirmed mechanism: scripts/ingest_lawfirms_zacchaeus_finkel.py calls
# `dedupe(target_rows + new_rows)` -- the stale existing row comes first in that list,
# so dedupe.py's own two-live-rows fallback (`a.merge(b)`) made it `self`, and self's
# already-non-null sale_date can never be displaced by this method's existing rule.
_VOLATILE_FIELDS = {
    "sale_date", "upset_bid_deadline", "opening_bid", "auction_status",
    "redemption_deadline",
}

# auction_status values (grep -rhoE 'auction_status\s*=\s*[\'"][a-z_]+[\'"]') that mean the
# matter is genuinely over, not just "not reported this pass" -- the only case where a
# newer NULL in another volatile field is allowed to erase an older value (a closed case's
# sale_date going null means "no longer applicable", not "we forgot to check this time").
# Deliberately conservative: a status like "bidding_closed" or "postponed" does not qualify
# -- the sale can still happen, so its date must not be erased.
_CLOSED_AUCTION_STATUSES = {"cancelled", "dismissed", "redeemed", "completed", "presumed_withdrawn"}

# How many superseded values to keep per field in raw["_volatile_history"] -- "nothing is
# lost" without growing raw without bound on a row that flips a field every run.
_VOLATILE_HISTORY_CAP = 5

# Raw sub-blocks that carry volatile facts at LEAF granularity, not as a top-level
# Listing field -- current_bid (raw['upset_bid']) and the owed amount/unpaid years
# (raw['tax_owed']) have no top-level field at all, only these. _deep_merge_dict's
# generic "b wins on leaf collision" is backwards for them in board_persist.py's
# dominant fresh.merge(prior) call (self=fresh=a, other=prior=b): PRIOR's leaf value
# wins whenever BOTH sides set it, so a current_bid that only ever appears inside this
# block is frozen the same way a top-level field used to be. 2026-12-22 (Iredell row):
# current_bid stuck at 23,100 while the live source already showed 25,000.
#
# Fixed as a LEAF-level recency correction, same-source only, applied AFTER the
# generic _deep_merge_dict below -- not a whole-block replace: nc_upset_bids.py's own
# _fold() merges two SAME-RUN, same-source parses of one page (table shape + text-block
# shape) where one side has a real minimum_upset_bid and the other only a derived
# estimate; a whole-block swap would pick whichever side merge() treats as "self" and
# silently drop the other side's only-this-side key entirely
# (test_fold_drops_the_derived_estimate_once_a_real_one_arrives caught exactly that).
# _deep_merge_dict already fills in a key missing on one side correctly; only a key
# BOTH sides set to a DIFFERING value needs recency, not a blind "other wins".
_VOLATILE_RAW_BLOCKS = {"upset_bid", "tax_owed"}

# Raw blocks that SEVERAL sources write for one parcel, each stamped with the sale date of the
# list it was read from (the county's yearly tax-sale list as a PDF and as a spreadsheet).
# Two copies with different sale dates are two CYCLES of the same list, not two opinions
# about one sale, so the later cycle replaces the earlier one whole: see _take_later_sale_cycle.
_SALE_CYCLE_BLOCKS = ("charleston_delinquent_tax",)


def _cycle_date(li: "Listing", block_key: str):
    block = (li.raw if isinstance(li.raw, dict) else {}).get(block_key)
    d = block.get("sale_date") if isinstance(block, dict) else None
    return str(d)[:10] if d else None


def _take_later_sale_cycle(out: "Listing", a: "Listing", b: "Listing") -> None:
    """When `a` and `b` both carry one of _SALE_CYCLE_BLOCKS with DIFFERENT sale dates, make
    `out` read the later cycle in every place a cycle shows: the block itself, raw.tax_owed,
    the row's sale_date and its redemption_deadline. Never one without the others.

    2026-12-23, Charleston: 996 rows held last cycle's PDF record (sale 2025-12-08) merged
    with this cycle's spreadsheet record (sale 2026-11-09). The field-by-field merge kept the
    first row's sale_date and redemption_deadline (existing value wins across sources) beside
    the newer record's bill year and balance: a 2025 bill with a sale dated December 2025.
    The earlier cycle's values go to raw["_volatile_history"]."""
    for block_key in _SALE_CYCLE_BLOCKS:
        da, db = _cycle_date(a, block_key), _cycle_date(b, block_key)
        if not da or not db or da == db:
            continue
        newer, older = (a, b) if da > db else (b, a)
        raw = out.raw if isinstance(out.raw, dict) else {}
        merged_block = raw.get(block_key) if isinstance(raw.get(block_key), dict) else {}
        # the newer cycle's leaves win; a leaf only the older copy has (an enrichment note) stays
        raw[block_key] = {**merged_block, **copy.deepcopy(newer.raw[block_key])}
        newer_owed = newer.raw.get("tax_owed")
        if isinstance(newer_owed, dict):
            if isinstance(older.raw.get("tax_owed"), dict) and older.raw["tax_owed"] != newer_owed:
                _stash_volatile_history(out, "raw:tax_owed", older.raw["tax_owed"])
            raw["tax_owed"] = copy.deepcopy(newer_owed)
        out.raw = raw
        for field_name in ("sale_date", "redemption_deadline"):
            cur, new = getattr(out, field_name), getattr(newer, field_name)
            if cur != new:
                _stash_volatile_history(out, field_name, cur)
                # a deadline the newer copy does not state is cleared, not kept from the old
                # cycle: the timing pass then derives it from the new sale date
                setattr(out, field_name, new)


def _stash_volatile_history(out: "Listing", field_name: str, old_value) -> None:
    """Record a volatile field's about-to-be-superseded value so a bad newer read (a
    parsing glitch, a source's own typo) is recoverable instead of silently gone."""
    if old_value is None:
        return
    raw = out.raw if isinstance(out.raw, dict) else {}
    entry = old_value.isoformat() if hasattr(old_value, "isoformat") else old_value
    hist = raw.setdefault("_volatile_history", {}).setdefault(field_name, [])
    if not hist or hist[-1].get("value") != entry:
        hist.append({"value": entry, "replaced_at": datetime.utcnow().isoformat() + "Z"})
    del hist[:-_VOLATILE_HISTORY_CAP]
    out.raw = raw


def _deep_merge_dict(a: dict, b: dict) -> dict:
    """Recursive dict merge. b's values win on leaf collisions, but
    nested dicts are merged (not overwritten).

    Used by Listing.merge() so that e.g. raw["gis"]["roof"] survives
    when other.raw["gis"] sets a different subkey like "year_built".
    Pre-fix, the shallow merge `{**self.raw, **other.raw}` wiped the
    entire raw["gis"] dict whenever both sides had something under it.
    """
    if not isinstance(a, dict):
        return b if isinstance(b, dict) else (b if b is not None else a)
    if not isinstance(b, dict):
        return a
    out = dict(a)
    for k, v in b.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge_dict(out[k], v)
        else:
            # Prefer non-None over None
            if v is not None or k not in out:
                out[k] = v
    return out


def _regate_merged_valuation(li: "Listing") -> None:
    """Re-run the ARV trust gate on a just-merged lead's raw['calc'] / raw['equity'].

    Only Listing.merge() calls this, right after `_deep_merge_dict` folds two copies
    of one property's `raw` dict together -- see the comment at that call site for
    why a dict-key union can resurrect a derived figure (max_bid_70, wholesale_mao,
    equity) that one side had already, correctly, withheld.

    The imports are LOCAL (not module-level) on purpose: valuation.grading imports
    Listing for type hints, and enrichment_equity imports Listing too, so either one
    importing this module at load time would be circular. Both are safe to import
    here because this function only runs when merge() is actually CALLED, by which
    point models.py has already finished defining Listing.
    """
    raw = li.raw if isinstance(li.raw, dict) else None
    if not isinstance(raw, dict):
        return

    from .valuation.grading import ARV_TRUST_BLOCKS_DERIVED, gate_calc_dict

    calc = raw.get("calc")
    if isinstance(calc, dict):
        gate_calc_dict(calc)

    # equity is not a Calc field (enrichment_equity.py runs as its own later pass and
    # writes raw['equity'] itself), so gate_calc_dict can't reach it -- same reason
    # grading.py's own "GATED ELSEWHERE" note gives for why the writer-side gate lives
    # in enrichment_equity, not here. Re-derive trust from the calc block ABOVE (now
    # itself re-gated, so this reads the merge's real, final arv_flags) and reuse the
    # one shared withholding function/prose so this can't drift from the normal path.
    from .enrichment_board_qa import _strip_equity_note_from_grade
    from .enrichment_equity import equity_arv_trust, withhold_equity

    level, flags = equity_arv_trust(li)
    if level in ARV_TRUST_BLOCKS_DERIVED:
        withheld = withhold_equity(li, level, flags)
        # Same gap enrichment_board_qa.py's own two withhold_equity() call sites had until
        # 2026-10-17 gap-sweep wave 6 (pipeline-grade-equity-current): withholding equity here
        # doesn't touch grade()'s own rationale/risk_score, so a merge that resurrects then
        # immediately re-withholds a bad equity figure can still leave the stale "high real
        # equity (N%)" note (and its score swing) sitting next to a withheld equity block. This
        # third call site -- Listing.merge()'s own re-gate, not board_qa's -- was missed by that
        # fix; it accounts for the dominant share of the check's 3,142 live violations (merges
        # are far more common than board_qa's shared-anchor/arv_outlier detection).
        if withheld and isinstance(li.raw, dict):
            _strip_equity_note_from_grade(li.raw)


def _normalize_case(case: str | None) -> str:
    """Strip every non-alphanumeric char, lowercase. So '24 SP 123',
    '24-SP-123', '24SP123', '2024-SP-00123' → '24sp123' / '2024sp00123'.

    Note: '24sp123' and '2024sp00123' still don't match — they're truly
    different year representations and stripped-zero issues. Leave as-is
    since a 2-vs-4-digit year mismatch could indicate different decades."""
    if not case:
        return ""
    return re.sub(r"[^a-zA-Z0-9]", "", case).lower()


class ListingType(str, Enum):
    FORECLOSURE_SALE = "foreclosure_sale"
    TAX_SALE = "tax_sale"
    TAX_LIEN = "tax_lien"
    # Not leads (owner decision 2026-12-22, docs/DPA_LEAD_RULES.md 2.1: a tax lead needs 2 or
    # more COMPLETED delinquent years). The record is kept; scripts/tax_label_sync.py moves a
    # row between these and tax_lien as its year count changes, and nothing scores them.
    # TAX_BILL_NOT_DUE: the only unpaid bill is the current one, before the state's late date.
    # TAX_ONE_YEAR_LATE: exactly one completed late year. A watch list.
    TAX_BILL_NOT_DUE = "tax_bill_not_due"
    TAX_ONE_YEAR_LATE = "tax_one_year_late"
    LIS_PENDENS = "lis_pendens"
    BANKRUPTCY = "bankruptcy"   # federal BK filing — a debtor-name distress signal, NOT a property listing
    REO = "reo"
    AUCTION = "auction"
    SHERIFF_SALE = "sheriff_sale"
    HOA_SALE = "hoa_sale"
    # DISTRESSED = motivated-seller / as-is / cash-only listings flagged via
    # description keywords on Realtor.com. Pre-foreclosure signal that hasn't
    # yet entered formal foreclosure proceedings.
    DISTRESSED = "distressed"
    # DIVORCE_NOTICE = service-by-publication divorce summons published
    # in NC Press Association legal notices. Motivated-seller signal —
    # contested divorces often force a property sale to divide assets.
    DIVORCE_NOTICE = "divorce_notice"
    # PROBATE_NOTICE = legally-required Notice to Creditors / Estate
    # filings published when an estate opens. Heirs typically want
    # to liquidate property fast (avoid carrying costs, split inheritance).
    PROBATE_NOTICE = "probate_notice"
    # ESTATE_LEAD = derived from obituary cross-reference: deceased
    # name matched against tax-record owner names. Property may not
    # yet be in formal probate but heirs are likely the new owners.
    ESTATE_LEAD = "estate_lead"
    # ELDERLY_DISABLED = owner carries a statutory age/disability property-tax
    # exemption (ELD 65+ / DIS totally-disabled / BLD blind / VET disabled-vet).
    # Property-keyed motivated-seller prospect (downsizing / can't maintain / heirs).
    ELDERLY_DISABLED = "elderly_disabled"
    # TAX_SALE_OVERAGE = the property has ALREADY sold at a delinquent-tax sale
    # for more than was owed; the FORMER owner is owed the surplus and often has
    # no idea it exists (SC counties do not proactively notify; claim windows
    # run years). Not a property-acquisition lead like every other type here --
    # the property is gone -- but exactly the "recently and involuntarily lost
    # real estate, verifiably owed money, findable by name" profile the
    # motivated-seller engine treats as a lead SOURCE: often still local,
    # financially motivated, and a warm entry point regardless of what they do
    # with the claim. First source: York County SC, $296-$35,286 per claim.
    TAX_SALE_OVERAGE = "tax_sale_overage"
    # LIEN_CLAIM = a claim of lien docketed with the clerk (a contractor's, supplier's or HOA's
    # claim against the owner: NC 'CV - Claim of Lien' / 'CV - Lien'). Not a lis pendens (no
    # pending action about the property), so it never feeds a lis_pendens column, lane or the HOT
    # gate; its own, lower-weight signal lien_claim (court_signals audit 2026-10-09).
    LIEN_CLAIM = "lien_claim"
    # STATE_LIEN = a lien a state agency recorded against a person (SC DEW unemployment
    # contributions or benefit overpayments). A distress signal of its own, never a county
    # property-tax delinquency (2026-12-30).
    STATE_LIEN = "state_lien"
    UNKNOWN = "unknown"


#: Auction/case dispositions that mean the matter is CLOSED, not actionable —
#: a shared constant (moved here 2026-09-15, not left inline in main.py's
#: _active_only(), specifically so scraper/derived-signal modules can import
#: it too without creating a scraper -> orchestrator dependency). Originally
#: single-purpose in main._active_only(); counties_sc.zombie_properties was
#: found the same day mislabeling every one of its rows as a "stalled
#: foreclosure" because it only checked for progression to an actual SALE
#: type, never a terminal court disposition like "dismissed" — a case that
#: was formally dismissed is RESOLVED, not stuck. Both now check the SAME
#: list instead of two copies that can drift apart.
TERMINAL_AUCTION_STATUSES: frozenset[str] = frozenset({
    "withdrawn",
    "cancelled",
    "canceled",
    "rescinded",
    "sold",
    "completed",
    # Terminal court / lien dispositions — the matter is closed, not actionable.
    "redeemed",
    "dismissed",
    "dismissed/settled",
    "satisfied",
    "disposed",
    "closed",
})


class PropertyKind(str, Enum):
    SINGLE_FAMILY = "single_family"
    CONDO = "condo"
    TOWNHOUSE = "townhouse"
    MULTI_FAMILY = "multi_family"
    MOBILE = "mobile"
    COMMERCIAL = "commercial"
    LAND = "land"
    MIXED = "mixed"
    UNKNOWN = "unknown"


#: the call gate's "work the other row" mark (scripts/apply_callable_audit.py)
DUPLICATE_HOLD = "call_duplicate_of"


def hold_identity(row) -> list:
    """What the duplicate hold records of the held and the kept row: source, parcel, street."""
    get = row.get if isinstance(row, dict) else lambda k: getattr(row, k, None)
    return [str(get("source") or ""), str(get("parcel_id") or "").strip().upper(),
            " ".join(str(get("street_address") or "").upper().split())]


def drop_duplicate_hold(merged, a, b) -> None:
    """A row that absorbed another row is the property's one row again and must be callable, or
    the property has no callable row at all. The hold stays only when the unmarked side is the
    held row itself seen again (same source, parcel and street, and not the kept row's)."""
    raw = merged.raw if isinstance(merged.raw, dict) else {}
    if DUPLICATE_HOLD not in raw:
        return
    ra, rb = (x.raw if isinstance(x.raw, dict) else {} for x in (a, b))
    ma, mb = ra.get(DUPLICATE_HOLD), rb.get(DUPLICATE_HOLD)
    if ma and mb:
        return
    mark, other = (ma, b) if ma else (mb, a)
    held = mark.get("held") if isinstance(mark, dict) else None
    if held and held != mark.get("keeper") and hold_identity(other) == held:
        return
    merged.raw = {k: v for k, v in raw.items() if k != DUPLICATE_HOLD}


class Listing(BaseModel):
    """A single foreclosure / tax sale / lien listing, normalized."""

    # Source attribution
    source: str = Field(description="Slug of the scraper that produced this row")
    source_url: str = Field(description="Reachable link to the listing detail page")

    # Listing categorization
    listing_type: ListingType = ListingType.UNKNOWN
    property_kind: PropertyKind = PropertyKind.UNKNOWN

    # Location
    street_address: str | None = None
    city: str | None = None
    state: str | None = None
    zip_code: str | None = None
    county: str | None = None
    parcel_id: str | None = None
    legal_description: str | None = None
    latitude: float | None = None
    longitude: float | None = None

    # Sale info
    sale_date: datetime | None = None
    sale_time: str | None = None
    sale_location: str | None = None
    opening_bid: float | None = None
    judgment_amount: float | None = None
    upset_bid_deadline: datetime | None = None
    auction_status: str | None = None  # active, postponed, withdrawn, cancelled
    redemption_deadline: datetime | None = None  # SC tax sale: sale_date + ~12mo (SC Code 12-51-90)
    foreclosure_process: str | None = None  # power_of_sale (NC) | judicial (SC) | tax

    # Parties
    plaintiff: str | None = None
    defendant: str | None = None
    trustee: str | None = None
    case_number: str | None = None

    # Property characteristics (best effort, often null)
    zoning: str | None = None
    acreage: float | None = None
    lot_size_sqft: float | None = None
    living_sqft: float | None = None
    living_sqft_estimated: bool = False  # True when living_sqft is a footprint×stories ESTIMATE
    bedrooms: float | None = None
    bathrooms: float | None = None
    year_built: int | None = None
    assessed_value: float | None = None
    market_value: float | None = None
    tax_value: float | None = None
    owner_name: str | None = None  # GIS-backfilled record owner (enrichment_gis_attrs)
    land_use: str | None = None    # GIS land-use / property-class string
    description: str | None = None

    # Provenance
    first_seen: datetime = Field(default_factory=datetime.utcnow)
    last_seen: datetime = Field(default_factory=datetime.utcnow)
    raw: dict[str, Any] = Field(default_factory=dict)

    def property_kind_value(self) -> str:
        """`property_kind` as a plain string, safe on ANY Listing construction path.

        `Listing.model_construct()` -- used throughout this codebase (backfill_comps.py,
        enrichment_data_quality.py's callers, dozens of scripts/backfill_*.py) specifically to
        skip pydantic validation/coercion for speed -- leaves property_kind exactly as the raw
        board JSON stored it: a plain str, not a PropertyKind member, so `.value` raises
        AttributeError on it. Found 2026-12-23 when a scoped data_quality pass built via
        model_construct() silently lost that field on every row (enrich_data_quality()'s own
        try/except swallowed the AttributeError as an "exception", counted but never surfaced).
        A few call sites already hand-rolled this same `hasattr(..., "value")` guard inline
        (enrichment_buyer_match.py, enrichment_strategy_fit.py, validation.py) -- this is that
        pattern, in one place, so it stops getting re-derived (or missed) call site by call
        site.
        """
        pk = self.property_kind
        if hasattr(pk, "value"):
            return pk.value
        return str(pk or "unknown")

    def dedupe_key(self) -> str:
        """Stable key used to de-duplicate across sources.

        Normalization rules (added per H3 fix 2026-05-08):
          - parcel: lowercase + strip every non-alnum char (so
            "1234-56-7890", "1234567890", "1234-56-7890.000" collapse).
            County included since parcel "1234" can collide across counties.
          - address: lowercase, expand common street-suffix abbreviations
            ('Street'→'st', 'Avenue'→'ave', etc.), collapse whitespace.
            zip optional — falls back to county+state when zip absent
            (most pre-enrich listings have no zip).
          - case_number: lowercase + strip non-alnum (so "24 SP 123",
            "24-SP-123", "24SP123", "2024-SP-00123" all collapse).
        """
        # parcel branch (strongest signal)
        if self.parcel_id and self.parcel_id.strip():
            p = _normalize_parcel(self.parcel_id)
            if p:
                county_part = (self.county or "").strip().lower()
                return f"parcel:{self.state or ''}:{county_part}:{p}"

        # address branch (with or without zip)
        # A road name with no house number is not an identity (addr_has_house_number).
        if (self.street_address and self.street_address.strip()
                and (not KEY_NEEDS_HOUSE_NUMBER
                     or addr_has_house_number(self.street_address))):
            addr = _normalize_addr(self.street_address)
            if addr:
                zip_part = (self.zip_code or "").strip()[:5]
                if zip_part:
                    return f"addr:{addr}|{zip_part}"
                # No zip — fall back to county+state which is usually
                # filled even pre-enrich.
                county_part = (self.county or "").strip().lower()
                if county_part:
                    return f"addr:{addr}|{self.state or ''}:{county_part}"

        # case_number + county branch
        if (self.case_number and self.case_number.strip()
                and self.county and self.county.strip()):
            c = _normalize_case(self.case_number)
            if c:
                return f"case:{self.state or ''}:{self.county.strip().lower()}:{c}"

        return f"url:{self.source_url}"

    def display_address(self) -> str:
        bits = [
            self.street_address,
            ", ".join(b for b in (self.city, self.state) if b),
            self.zip_code,
        ]
        return " ".join(b for b in bits if b)

    def merge(self, other: "Listing") -> "Listing":
        """Merge another listing into this one, preferring non-null values.

        M1 fix (2026-05-08):
          - Numeric monetary fields (opening_bid, tax_value, judgment_amount,
            arv, etc.) treat 0/0.0 as falsy. Pre-fix, a scraper that wrote
            opening_bid=0.0 (before validation cleared it) blocked a real
            bid from filling on merge.
          - first_seen = min(self.first_seen, other.first_seen) so the
            earliest sighting is preserved across merges.
          - raw is deep-merged instead of shallow — preserves nested
            subkeys (raw["gis"]["roof"] survives when other.raw["gis"]
            sets different subkeys).
          - Multi-source attribution: every source slug + URL the listing
            has been seen at is recorded in raw["also_seen_in"]. The
            primary source/source_url remain on self for compatibility,
            but dashboard popouts can read also_seen_in to show all
            attributions (e.g. "brock_scott + nc_ecourts").
        """
        out = self.model_copy(deep=True)

        # Fields where 0 should be treated as missing (validation may
        # later overwrite, but during merge we shouldn't preserve a
        # bogus zero over a real value).
        _MONEY_FIELDS = {
            "opening_bid", "tax_value", "judgment_amount",
            "estimated_value", "arv", "estimated_repair_cost",
        }

        def _is_falsy_for_merge(field_name: str, value) -> bool:
            if value is None:
                return True
            if value == "":
                return True
            if field_name in _MONEY_FIELDS and value == 0:
                return True
            return False

        # Same-source volatile-field recency: only when self and other are the SAME
        # source do we trust last_seen as "which one actually re-observed this field
        # more recently" -- a different, unranked source's last_seen says nothing about
        # whether IT re-checked this particular fact, so cross-source fields keep the
        # existing fill-only rule below unchanged.
        same_source_volatile = self.source == other.source
        # (field_name, superseded_value) pairs -- applied to out.raw AFTER the deep-merge
        # below, which otherwise overwrites out.raw wholesale with self.raw/other.raw and
        # would wipe out any history stashed into out.raw during this loop.
        superseded: list[tuple[str, object]] = []

        for field_name in self.model_fields:
            if field_name in {"first_seen", "last_seen", "raw",
                              "source", "source_url"}:
                continue
            current = getattr(out, field_name)
            new = getattr(other, field_name)
            current_falsy = _is_falsy_for_merge(field_name, current)
            new_falsy = _is_falsy_for_merge(field_name, new)

            if field_name in _VOLATILE_FIELDS and same_source_volatile:
                newer, older = (self, other) if self.last_seen >= other.last_seen else (other, self)
                newer_val, older_val = getattr(newer, field_name), getattr(older, field_name)
                newer_falsy = _is_falsy_for_merge(field_name, newer_val)
                older_falsy = _is_falsy_for_merge(field_name, older_val)
                if not newer_falsy:
                    if newer_val != current and not current_falsy:
                        superseded.append((field_name, current))
                    setattr(out, field_name, newer_val)
                elif not older_falsy:
                    # Newer read is null: a source that doesn't re-report this field every
                    # pass is not announcing "it's gone" -- UNLESS it just reported the
                    # case closed, in which case null genuinely means no-longer-applicable.
                    newer_status = getattr(newer, "auction_status", None)
                    erase = (field_name != "auction_status"
                             and newer_status in _CLOSED_AUCTION_STATUSES)
                    setattr(out, field_name, None if erase else older_val)
                continue

            if current_falsy and not new_falsy:
                setattr(out, field_name, new)

        # Provenance: keep earliest first_seen, latest last_seen
        out.first_seen = min(self.first_seen, other.first_seen)
        out.last_seen = max(self.last_seen, other.last_seen)

        # Deep-merge raw (preserves nested subkeys instead of clobbering)
        out.raw = _deep_merge_dict(self.raw, other.raw)
        drop_duplicate_hold(out, self, other)

        # Stash volatile-field history now (after the raw deep-merge above, which would
        # otherwise overwrite anything written into out.raw during the field loop).
        for field_name, old_value in superseded:
            _stash_volatile_history(out, field_name, old_value)

        # Volatile RAW blocks (same-source only): correct only the LEAVES both sides
        # set to a DIFFERING value, using recency -- see _VOLATILE_RAW_BLOCKS above.
        # A leaf present on only one side was already filled in correctly by the
        # generic deep merge above; this only overrides a genuine same-source conflict.
        if same_source_volatile:
            newer_li, older_li = (
                (self, other) if self.last_seen >= other.last_seen else (other, self))
            newer_raw = newer_li.raw if isinstance(newer_li.raw, dict) else {}
            older_raw = older_li.raw if isinstance(older_li.raw, dict) else {}
            for block_key in _VOLATILE_RAW_BLOCKS:
                newer_block = newer_raw.get(block_key)
                older_block = older_raw.get(block_key)
                if not (isinstance(newer_block, dict) and isinstance(older_block, dict)):
                    continue  # nothing to reconcile -- one side has no block at all
                out_block = out.raw.get(block_key)
                if not isinstance(out_block, dict):
                    continue
                for leaf_key in set(newer_block) | set(older_block):
                    newer_val, older_val = newer_block.get(leaf_key), older_block.get(leaf_key)
                    if newer_val is None or older_val is None or newer_val == older_val:
                        continue  # one side silent on this leaf, or they agree: no conflict
                    _stash_volatile_history(out, f"raw:{block_key}:{leaf_key}", older_val)
                    out_block[leaf_key] = newer_val

        # Two cycles of one yearly list (any sources): the later cycle wins as a whole.
        _take_later_sale_cycle(out, self, other)

        # Re-apply the ARV trust gate to whatever survived the merge. _deep_merge_dict
        # unions DICT KEYS: it can overwrite or add a key either side names, but a key
        # ABSENT from a dict is invisible to it, so it can never delete one. calc.to_dict()
        # / the equity withheld-marker both drop a gated field's key entirely rather than
        # writing None -- that is precisely what lets the dashboard/CSV render nothing for
        # a withheld figure (see grading.apply_arv_trust_gate's docstring). So a merge
        # between a freshly-gated copy of a lead (arv now flagged contradicted, max_bid_70/
        # wholesale_mao/equity correctly absent) and an older, un-gated copy of the SAME
        # lead (last written before the contradiction was detected, or before whatever code
        # change taught the gate about this flag) resurrects the withheld figure: the old
        # copy's key is still there, the new copy has no key to overwrite it with, so the
        # union keeps the stale one. This is exactly the "money computed from another
        # property's record" bug 48187218 closed for a fresh compute()+grade() pass, minus
        # the merge path -- dedupe() (three call sites) and merge_duplicate_rows() both
        # fold duplicate/multi-source copies of one property through this same method, so
        # fixing it once here reaches all of them, the same "one seam" apply_arv_trust_gate
        # already relies on for every OTHER producer of raw['calc'].
        _regate_merged_valuation(out)

        # Multi-source attribution — keep EVERY source AND its link so the operator can open each
        # source for one property (e.g. ROD + assessor + law-firm), instead of hunting them down
        # by hand. Stored as {source, url} dicts; the primary stays on source/source_url.
        #
        # Start from SELF's list, not out.raw's (fixed 2026-10-06). _deep_merge_dict lets the
        # other side's leaf win, and also_seen_in is a list leaf, so out.raw held only OTHER's
        # list whenever other had one: every row self had already absorbed vanished from the
        # attribution. A group merged one row at a time (dedupe, merge_prior_board) lost its
        # earlier members' sources and links as soon as it took in a row that carried its own
        # list, and with them the only trace of those rows (2026-10-05 VM run audit).
        #
        # 2026-10-09 (audit regressions): an entry is one (source, url) pair, not one url. Two
        # sources that publish the same page (multi_year_delinquent_tax and pickens_delinquent_
        # parcels both cite the county's delinquent-tax page) used to keep one entry, so the other
        # source vanished from the row (149 rows of the gated d42058b3 run) and every per-source
        # count read it as lost. Each entry also keeps the absorbed record's listing_type: which
        # record becomes the merge base depends on the order rows arrive in, and the base's type
        # is the row's listing_type, so an estate lead folded under a tax-roll row lost its
        # estate_lead signal (125 rows); distress_score credits the absorbed life-event types.
        seen: list[dict] = []

        def _lt(v):
            v = getattr(v, "value", v)
            return str(v) if v not in (None, "", "unknown") else None

        def _add(src, url, lt=None):
            if not url or (url == out.source_url and src == out.source):
                return  # the primary record already lives on source / source_url
            for d in seen:
                if d.get("url") == url and d.get("source") == src:
                    if lt and not d.get("listing_type"):
                        d["listing_type"] = lt
                    return
            e = {"source": src, "url": url}
            if lt:
                e["listing_type"] = lt
            seen.append(e)

        for d in ((self.raw or {}).get("also_seen_in") or []):
            # self's own entries are kept as they are (as before, when other had no list)
            if isinstance(d, dict) and not (d.get("url") and any(
                    e.get("url") == d.get("url") and e.get("source") == d.get("source") for e in seen)):
                seen.append(dict(d))
        _add(other.source, other.source_url, _lt(other.listing_type))
        for d in (other.raw.get("also_seen_in") or []):
            if isinstance(d, dict):
                _add(d.get("source"), d.get("url"), _lt(d.get("listing_type")))
        if seen:
            out.raw["also_seen_in"] = seen
        if out.listing_type is ListingType.STATE_LIEN:
            from .state_lien import county_tax_present
            if county_tax_present(out.raw, out.source):
                out.listing_type = ListingType.TAX_LIEN      # the county's tax record keeps its signal
        return out
