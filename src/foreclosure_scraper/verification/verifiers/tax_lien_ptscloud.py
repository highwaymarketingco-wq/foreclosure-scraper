"""tax_lien, NC counties billed on Farragut's NC PTS Cloud (BillPWA): is there a real delinquent
property-tax balance on this parcel?

The second tax_lien adapter (the reference is tax_lien_buncombe; docs/HANDOFF.md item 66). Same
SIGNAL, same GOVERNS, same verdict meanings, so its verdicts land in the one tax_lien ledger.

SOURCE. bcpwa.ncptscloud.com, the county's own public tax-bill search (the same Farragut app the
counties_nc.nc_ptscloud_delinquent_tax roll downloads from). Plain JSON GETs, no login, no CAPTCHA,
the county chosen by an X-Tenant header (the SPA sends the URL's first path segment). Read from
the SPA bundle and live-verified 2026-10-06:

    GET /api/SimpleBillSearch?query=<parcel>&pageIndex=0&pageSize=100&billSubtypes=Real Property
        -> {totalCount, results: [{id, billNumber, taxYear, parcelId, billParentType, billType,
            billStatus (PAID/UNPAID/DEFERRED), originalBillAmount, amountDue, flags, owner...}]}
           every bill on the parcel, all years (the query also matches bill numbers and
           addresses, so results are kept only where parcelId equals the parcel asked for)
    GET /api/GetbillDetails?BillId=<id>
        -> {interestBeginDate, lastPaymentDate, interestPaid, transactions: [{transactionType,
            transactionCreationDate, ...}], ...}   one bill: was it paid after interest began?

A `tenant=` query parameter is appended to both (the API ignores it) so every URL names its
county: the capture/replay key and the evidence URL are unique per tenant.

TENANTS. Of the 17 X-Tenant values the roll scraper declares, the bill search answers for 8
(GetBillSearchFilters 200 and a real parcel found, 2026-10-06): Beaufort, Forsyth, Guilford,
Henderson, Hyde, Madison, Orange, Pitt. Burke, Cumberland, Durham, Hertford, Mecklenburg,
Randolph, Rutherford, Stokes and Wayne answer HTTP 500 there (IsValidTenant is false for
Rutherford and Burke; the others hold a download list but no bill search); they are not covered.

WHICH ROWS. NC rows (never Buncombe: tax_lien_buncombe owns those) whose tax claim this county's
record can answer (verifiers/_tax_common.py: a tax_lien/tax_sale listing type that is not a
federal/state/lien-agent lien, a delinquency flag, or the roll's own block), in a covered county,
or carrying the roll's block when the row IS the roll's row (source nc_ptscloud_delinquent_tax)
whatever county a geocoder later gave it (95 such rows sit in Catawba/Lincoln/Cleveland...).
A block merged into a row of another county from another source is not trusted.

WHICH PARCEL. The billing system keys bills by its own parcel number (Henderson/Hyde: the REID,
Guilford/Pitt/Beaufort: an account number, Forsyth/Orange: the PIN), not always the board's
parcel_id. Tried in order, until one returns bills for exactly that parcelId, at most 2 searches:
the roll block's PARCEL_NUM (parcel_raw, parcel), the land-records REID (raw.lrcpwa.reid, Henderson
/Madison/Hyde: the same number there), the board's parcel_id.

VERDICTS (a levy-year Y bill is delinquent once unpaid on January 6 of Y+1, G.S. 105-360; the
bill's own interestBeginDate decides "paid late"):
  confirmed    a Real Property bill of a delinquent-eligible year with an amount due today, on the
               row's own parcel, with the owner agreeing (CONFIRMED BINDS ..., v4, below).
  stale        nothing delinquent today, the parcel carries the row's address (v2), and the claimed
               year (else the latest delinquent-eligible year) was PAID on or after its
               interest-begin date. Interest paid alone is not lateness (v2).
  refuted      nothing delinquent today, the parcel carries the row's address, and the bill(s)
               checked were paid before interest began.
  unconfirmed  no tenant / no parcel / not found / fetch or parse failure / tenant unhealthy this
               run / parcel billing ended before the latest eligible levy / only a deferred
               balance / bill details unreadable / the parcel's property address is not the row's
               and no parcel carrying the row's address could be followed
               (address_parcel_mismatch) / interest was paid but no payment is dated after
               interest began (interest_without_late_payment).

ADDRESS BINDING (v2). Every bill the search returns carries propertyAddress1. Before a stale or
refuted answer the parcel checked must carry the row's address: Henderson parcel 106171 is
"807 ROBINSON TER", and a board row "810 ROBINSON TERRACE" had been bound to it through a roll
block merge and judged stale (2026-10-06 recheck). A matching address binds; otherwise the row's
address is searched (the same SimpleBillSearch, query "<number> <street>": the API matches text as
the county writes it, so no suffix): this parcel among the matches binds, exactly one other
parcel is verified INSTEAD (evidence followed_from_parcel), anything else is unconfirmed. A row
with no house-numbered address, or a county address with no usable number ("0 NO ADDRESS
ASSIGNED"), has nothing to compare and is judged on its parcel as before.
WHICH PARCEL, WHEN THE ADDRESS NAMES ANOTHER (v3). When the row's own parcel carries a REAL other
address and exactly one other parcel carries the row's, the one that carries it decides only with
proof the row's parcel is wrong (_tax_common.account_choice: a resolver attached it, or the board
owner matches the address parcel and not the row's own); otherwise the verifier cannot tell which
account is right and answers unconfirmed, reason ambiguous_account (never stale or refuted). A
county address with no usable number contradicts nothing (the address parcel decides, as in v2).
The row's parcel names another address and nothing carries the row's: address_not_found.

TWO CLAIMS, THE BILL HISTORY (v3; _tax_common, TWO CLAIMS). When nothing is owed, the bill details
of every PAID delinquent-eligible bill from levy 2019 on are read (the claimed years' and the
latest ones first, at most 12) and the evidence records late_levy_years, the late payment dates
per year and the chronic_claim judged on them (confirmed at 3 late levy years: the scorer's
tax_lien_chronic rule); `governs` is per record (governs_for), so a parcel that is paid up today
and paid late in most recent years is refuted or stale for `tax_lien` and keeps `tax_lien_chronic`.
stale: a claimed year, the latest year, or a bill that was already delinquent when the board first
saw the row (first_seen) was paid late; refuted: those were paid on time.
A row typed tax_lien by another lien's source that is covered through its own claim (a mixed row)
gets its verdict as is: the qualified GOVERNS (_tax_common) never ends that lien's listing type.

CONFIRMED BINDS TO THE ROW'S OWN PARCEL AND OWNER (v4, 2026-10-07). Until v3 the address binding and
the owner category only guarded stale / refuted: a `confirmed` answer was whatever the first parcel
searched owed, and 15 of the 54 confirmed verdicts carried a bill owner different from the row's
owner and 4 only a partial one (live re-check for the lawyer package: the roll block of a
neighbouring parcel had been merged into four unrelated Henderson rows, 20 L M Morgan Rd, 38
Macedonia Rd and others; 1718 Sugarloaf Mountain Rd read another parcel's $1,233; 38 Macedonia Rd is
only the MAILING address of a parcel whose own situs is 2014 Pace Mountain Rd). Now `confirmed` needs:
  1. a parcel that is the row's. Its number is one the ROW carries (row_parcel_ids: the board
     parcel_id, the land-records REID, or, on the roll's own row, the roll's parcel number) and that
     matches EXACTLY (not a number a resolver attached: raw parcel_from_geo / parcel_from_address is a
     guess), or the parcel's CURRENT situs address equals the row's (_bind: the bills, else the
     address search, else account_choice / address_not_found, as for stale / refuted). A roll block
     merged into another source's row is a claim about ITS parcel, not the row's: with no address
     match it is unconfirmed (roll_block_unbound) or followed to the parcel that carries the row's
     address. An exact number binds `confirmed` even when the county printed another address (the
     PTS property-address field is often the owner's mailing address: Guilford, Pitt, old Madison
     bills); the relation is recorded (address_binding parcel_number), never a veto. The harmful
     answers (stale / refuted) still need the address.
  2. CURRENT addresses only (_addresses / _candidates). A parcel carries an address only through its
     newest tax year's bills: parcel 9935114's 2024-2026 bills say 2014 PACE MOUNTAIN RD while its
     older bills say 38 MACEDONIA RD (the owner's mailing address). A mailing address binds nothing.
  3. the owner on the bills (the delinquent bills' and the latest bill's, surname-first or natural
     order, any case, suffixes and ET AL ignored: tc.owner_category) agrees with the row's owner. A
     differing or partial owner is unconfirmed (bill_owner_differs, bill_owner_partial) unless the
     parcel number matches EXACTLY (owner_corroborated_by pin_exact). A missing owner on either
     side contradicts nothing. The owner on an old unpaid bill counts: a parcel sold since still
     names the old owner on its old bill (9 of the 19 flagged rows, 4 Forsyth and 5 Madison, were that:
     the roll's owner is the owner of the unpaid bill, the latest bill names a later owner).
Unconfirmed never suppresses (the registry only ends a claim on stale / refuted).

Evidence (public ledger: a whitelist, no names, no mailing addresses): API and page URLs, tenant,
the tax parcel searched and where it came from, the board parcel, per-year delinquent amounts,
total, years, the not-yet-delinquent current levy, deferred amounts, the county's bill flags
(DLQ, FORECLOSURE, ADVERTISED, ...), claimed years and bill, bills checked (paid-on, interest
begin, interest paid), and the county owner vs board owner CATEGORY only.

FETCHING. One request at a time per host (the sweep's Fetcher paces it), every search and bill
cached for the run, a tenant that fails twice in a run (or answers a non-JSON page) is skipped
for the rest of the run (unconfirmed, never refuted).
"""
from __future__ import annotations

import json
import re
import weakref
from datetime import date, datetime
from typing import Any, Optional
from urllib.parse import quote

from ..core import VerificationResult, result
from ... import payment_history as ph
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v4"         # v4 (2026-10-07): `confirmed` binds to the row's own parcel (the same
                       # address binding as stale / refuted, a merged roll block is not the row's
                       # parcel) and to the row's owner (bill_owner_differs / bill_owner_partial
                       # unless the parcel number matches exactly).
                       # v3 (2026-10-06): two claims judged apart (current vs chronic, bill history of
                       # levy 2019 on, per-record governs), stale for a claimed year / a bill
                       # delinquent at first_seen paid late, the address is followed only with
                       # proof (ambiguous_account / address_not_found), address-scoped ledger.
                       # v2: address binding; interest alone is not lateness
TTL_DAYS = 30
RETRY_DAYS = 7
SOURCE = "bcpwa.ncptscloud.com"
GOVERNS = tc.GOVERNS          # tax_lien:property_tax, tax_sale:property_tax, ... (_tax_common)
governs_for = tc.governs_for  # per record: a confirmed chronic claim keeps tax_lien_chronic
ROW_SUMMARY_EXCLUDE = ("owner_name",)

BASE = "https://bcpwa.ncptscloud.com"
SEARCH_URL = (BASE + "/api/SimpleBillSearch?query={q}&pageIndex=0&pageSize=100&taxYears="
              "&billStatuses=&billSubtypes=Real%20Property&tenant={tenant}")
DETAIL_URL = BASE + "/api/GetbillDetails?BillId={bill_id}&tenant={tenant}"
PAGE_URL = BASE + "/{slug}/bill-search"
BILL_PAGE_URL = BASE + "/{slug}/bill-detail/{bill_id}"

#: X-Tenant values whose bill search answers (live-verified 2026-10-06; see TENANTS above)
BILL_TENANTS = ("Beaufort", "Forsyth", "Guilford", "Henderson", "Hyde", "Madison", "Orange", "Pitt")
_BY_COUNTY = {t.lower(): t for t in BILL_TENANTS}
#: land-records REID == the billing parcelId (Henderson 106725, Hyde 15796, live 2026-10-06)
LRC_REID_TENANTS = frozenset({"Henderson", "Madison", "Hyde"})
ROLL_SLUG = "counties_nc.nc_ptscloud_delinquent_tax"
ROLL_KEY = "nc_ptscloud_delinquent_tax"
MAX_SEARCHES = 2
GUILFORD_MAP_ID_LEN = 10     # see parcel_candidates
MAX_ADDRESS_CANDIDATES = 4   # parcels with a bill at the row's address whose current address is read
MAX_BILL_CHECKS = 2
TENANT_MAX_FAILURES = 2
TIMEOUT_S = 30.0

_NAME = __name__.rsplit(".", 1)[-1]


# ---------------------------------------------------------------------------
# which rows, which tenant, which parcel (pure)
# ---------------------------------------------------------------------------

def roll_block(row: Any) -> Optional[dict]:
    b = tc.raw_of(row).get(ROLL_KEY)
    return b if isinstance(b, dict) else None


def tenant_of(row: Any) -> tuple[Optional[str], Optional[dict]]:
    """(X-Tenant, the roll block when it is this row's own claim) or (None, None)."""
    county = str(tc.g(row, "county") or "").strip().lower()
    blk = roll_block(row)
    if blk is not None:
        t = str(blk.get("tenant") or "").strip()
        if t in BILL_TENANTS and (t.lower() == county or tc.g(row, "source") == ROLL_SLUG):
            return t, blk
    t = _BY_COUNTY.get(county)
    return (t, None) if t else (None, None)


#: A roll row whose tax claim was withdrawn (scripts/withdraw_unsupported_tax_claims.py: the roll
#: block was emptied, nothing on the row stated the claim). The withdrawal kept the roll's own
#: parcel number, read from the row's scrape-time description. That number can still be asked of
#: the county (owner decision 2026-12-24): a delinquent bill on it WHOSE OWNER IS THE ROW'S OWNER
#: confirms the claim and the row gets its type back (scripts/withdraw_unsupported_tax_claims.py
#: --restore UNDO --county-confirmed).
#: The number alone never does: it came from a description, so it is the row's own but not exact.
WITHDRAWN_KEY = "tax_claim_withdrawn"
WITHDRAWN_PARCEL = "roll_parcel_in_description"
#: the same number on a row this check already put back (the restore keeps it, so the row can be
#: asked again when its answer ages out)
RESTORED_KEY = "tax_claim_restored"
RESTORED_PARCEL = "roll_parcel"
WITHDRAWN_FROM = "withdrawn_roll_parcel"


def withdrawn_roll_parcel(row: Any) -> Optional[str]:
    """The roll parcel number a withdrawn roll row kept, else None. Only the roll's own row, only
    while it has no roll block (a later scrape that restores the block is read the usual way)."""
    if tc.g(row, "source") != ROLL_SLUG or roll_block(row) is not None:
        return None
    raw = tc.raw_of(row)
    for block, field in ((WITHDRAWN_KEY, WITHDRAWN_PARCEL), (RESTORED_KEY, RESTORED_PARCEL)):
        m = raw.get(block)
        num = str(m.get(field) or "").strip() if isinstance(m, dict) else ""
        if _key(num):
            return num
    return None


def applies(row: dict) -> bool:
    if str(row.get("state") or "").strip().upper() != "NC":
        return False
    if str(row.get("county") or "").strip().lower() == "buncombe":
        return False                                   # tax_lien_buncombe's rows, never both
    tenant, blk = tenant_of(row)
    return tenant is not None and (tc.claims_property_tax(row, blk is not None)
                                   or withdrawn_roll_parcel(row) is not None)


def parcel_candidates(row: Any, tenant: str, blk: Optional[dict]) -> list[tuple[str, str]]:
    """[(parcel, where it came from)], best first, distinct, placeholders dropped."""
    out: list[tuple[str, str]] = []
    wd = withdrawn_roll_parcel(row)
    if wd:
        out.append((wd, WITHDRAWN_FROM))
    if blk:
        for k in ("parcel_raw", "parcel"):
            out.append((str(blk.get(k) or "").strip(), "roll_block"))
    lrc = tc.raw_of(row).get("lrcpwa")
    if tenant in LRC_REID_TENANTS and isinstance(lrc, dict) and \
            str(tc.g(row, "county") or "").strip().lower() == tenant.lower():
        out.append((str(lrc.get("reid") or "").strip(), "lrcpwa_reid"))
    board = str(tc.g(row, "parcel_id") or "").strip()
    # Guilford bills are keyed by account number (4 to 6 digits). A 10 or 13 digit board id is
    # a map number (PIN / REID form) the search never matches (931 rows answered
    # parcel_not_found, 2026-12-28), so it is not asked.
    if not (tenant == "Guilford" and len(tc.alnum(board)) >= GUILFORD_MAP_ID_LEN):
        out.append((board, "board_parcel"))
    seen, keep = set(), []
    for p, src in out:
        k = tc.alnum(p)
        if not k or set(k) <= {"0"} or k in seen:
            continue
        seen.add(k)
        keep.append((p, src))
    return keep


#: pageSize in SEARCH_URL: an answer with this many results may be cut off
SEARCH_PAGE_SIZE = 100
#: pages of an owner search read before giving up (6 pages = 600 bills)
OWNER_SEARCH_MAX_PAGES = 6
assert "pageIndex=0&" in SEARCH_URL
assert f"pageSize={SEARCH_PAGE_SIZE}&" in SEARCH_URL

#: raw blocks of a published delinquent-tax LIST (a newspaper advertisement under G.S. 105-369):
#: owner, levy year and the principal advertised, no parcel number and no bill number
ADVERTISED_KEYS = ("albemarle_observer_tax_list",)


def advertised_claim(row: Any) -> Optional[tuple[str, int, frozenset]]:
    """(owner, levy year, advertised amounts) when the row is a published tax list's own row with
    nothing to look a parcel up by; else None."""
    raw = tc.raw_of(row)
    for k in ADVERTISED_KEYS:
        blk = raw.get(k)
        if not isinstance(blk, dict) or k.rsplit("_", 1)[0] not in str(tc.g(row, "source") or ""):
            continue
        if str(blk.get("county") or "").strip().lower() != str(tc.g(row, "county") or "").strip().lower():
            continue                                    # the list is another county's
        owner = str(blk.get("owner") or tc.g(row, "owner_name") or "").strip()
        year = tc.to_int(blk.get("list_year"))
        amounts = {blk.get("total_due"), *[b.get("amount") for b in (blk.get("bills") or []) if isinstance(b, dict)]}
        amounts = frozenset(round(float(a), 2) for a in amounts if isinstance(a, (int, float)) and a > 0)
        if owner and 1900 < year < 2100 and amounts:
            return owner, year, amounts
    return None


_QUERY_SKIP = frozenset({"ESTATE", "OF", "HEIRS", "THE", "UNKNOWN", "ET", "AL"})


def owner_query(owner: str) -> str:
    """What to type in the bill search for an owner: the surname and the first given name
    ('ABRAMS, SHELIA MCCULLOUGH' -> 'ABRAMS SHELIA'), or an entity's first two words. Apostrophes
    stay (the county writes O'NEAL); words that name no one (ESTATE OF, HEIRS) are skipped."""
    words = [w for w in re.sub(r"[^A-Za-z0-9' ]+", " ", owner).split() if w.upper() not in _QUERY_SKIP]
    return " ".join(words[:2])


def _name_tokens(name: Any) -> frozenset:
    return frozenset(re.sub(r"[^A-Z0-9]+", " ", str(name or "").upper()).split())


def same_name_exactly(owner: str, r: dict) -> bool:
    """The bill names the row's owner word for word (order and punctuation aside). The list this
    row comes from is the county's own advertisement, so the name is the county's spelling; a
    looser match (owner_match 'same') takes JOHN SR for JOHN JR and a relative for the owner."""
    want = _name_tokens(owner)
    if len(want) < 2:
        return False
    n1, n2 = _name_tokens(r.get("ownerName1")), _name_tokens(r.get("ownerName2"))
    return want in (n1, n2, n1 | n2) and bool(n1 or n2)


def advertised_parcels(payload: Any, owner: str, year: int, amounts: frozenset) -> list[str]:
    """Parcels with a Real Property bill of the advertised levy year whose ORIGINAL amount is an
    advertised amount to the cent and whose owner is the row's owner, word for word. Both must
    hold: a name alone finds every parcel of every namesake, an amount alone is not a person."""
    out: list[str] = []
    for r in (payload.get("results") if isinstance(payload, dict) else None) or []:
        if not isinstance(r, dict) or not str(r.get("billParentType") or "").lower().startswith("real"):
            continue
        orig = r.get("originalBillAmount")
        if tc.to_int(r.get("taxYear")) != year or not isinstance(orig, (int, float)) \
                or round(float(orig), 2) not in amounts:
            continue
        if not same_name_exactly(owner, r):
            continue
        pid = str(r.get("parcelId") or "").strip()
        if _key(pid) and pid not in out:
            out.append(pid)
    return out


def _key(p: Any) -> str:
    """alnum identifier of a parcel number, '' for a placeholder (empty, all zeros)."""
    k = tc.alnum(p)
    return "" if not k or set(k) <= {"0"} else k


def row_parcel_ids(row: Any, tenant: str, blk: Optional[dict]) -> tuple[frozenset, frozenset]:
    """(own, exact): the billing-parcel numbers that are the ROW'S OWN, and those among them that
    corroborate a differing owner (module doc, CONFIRMED BINDS TO THE ROW'S OWN PARCEL AND OWNER).
    own: the board parcel_id, the land-records REID (Henderson / Madison / Hyde, the row's own
    county), and, on the roll's OWN row (source nc_ptscloud_delinquent_tax), the roll block's
    parcel numbers. A roll block merged into another source's row is a claim about its own parcel,
    not a number the row carries. exact: own, minus the numbers a resolver attached (raw
    parcel_from_geo / parcel_from_address: a guess, not corroboration) and minus the block of a
    roll row a geocoder moved to another county (claim_county_differs)."""
    own: set[str] = set()
    exact: set[str] = set()
    resolved = tc.parcel_resolved(row)

    def add(num: Any, *, exact_ok: bool) -> None:
        k = _key(num)
        if k:
            own.add(k)
            if exact_ok:
                exact.add(k)

    add(tc.g(row, "parcel_id"), exact_ok=not resolved)
    lrc = tc.raw_of(row).get("lrcpwa")
    if tenant in LRC_REID_TENANTS and isinstance(lrc, dict) and \
            str(tc.g(row, "county") or "").strip().lower() == tenant.lower():
        add(lrc.get("reid"), exact_ok=not resolved)
    if blk is not None and tc.g(row, "source") == ROLL_SLUG:
        moved = tenant.lower() != str(tc.g(row, "county") or "").strip().lower()
        for k in ("parcel_raw", "parcel"):
            add(blk.get(k), exact_ok=not moved)
    add(withdrawn_roll_parcel(row), exact_ok=False)     # read from a description: never exact
    return frozenset(own), frozenset(exact)


def claimed_years(row: Any, blk: Optional[dict]) -> list[int]:
    years = tc.claimed_years_common(row) | tc.source_block_years(row)
    if blk:
        years.add(tc.to_int(blk.get("tax_year")))
    return sorted((y for y in years if 1990 < y < 2100), reverse=True)


# ---------------------------------------------------------------------------
# the rules (pure)
# ---------------------------------------------------------------------------

def delinquent_from(year: int) -> date:
    """First day a levy-year bill is delinquent: January 6 of the next year (G.S. 105-360)."""
    return date(year + 1, 1, 6)


def is_eligible(year: int, today: date) -> bool:
    return today >= delinquent_from(year)


def latest_eligible(today: date) -> int:
    return today.year - 1 if is_eligible(today.year - 1, today) else today.year - 2


def bills_of(payload: Any, parcel: str) -> list[dict]:
    """The Real Property bills of exactly this parcel from a SimpleBillSearch answer."""
    res = payload.get("results") if isinstance(payload, dict) else None
    want = tc.alnum(parcel)
    out = []
    for r in res or []:
        if not isinstance(r, dict) or tc.alnum(r.get("parcelId")) != want:
            continue
        if not str(r.get("billParentType") or "").lower().startswith("real"):
            continue
        y = tc.to_int(r.get("taxYear"))
        if not 1900 < y < 2100:
            continue
        due = r.get("amountDue")
        out.append({"id": str(r.get("id") or ""), "bill": r.get("billNumber"), "year": y,
                    "address": r.get("propertyAddress1") or r.get("propertyAddress"),
                    "status": str(r.get("billStatus") or "").upper(),
                    "due": round(float(due), 2) if isinstance(due, (int, float)) else 0.0,
                    "original": r.get("originalBillAmount"),
                    "flags": [str(f) for f in (r.get("flags") or []) if f],
                    "owners": [r.get("ownerName1"), r.get("ownerName2"),
                               *[(a.get("formattedName") or a.get("name")) if isinstance(a, dict)
                                 else a for a in (r.get("additionalOwners") or [])]]})
    out.sort(key=lambda b: (-b["year"], b["bill"] or ""))
    return out


def _dt(v: Any) -> Optional[date]:
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "")[:19]).date()
    except ValueError:
        return None


def paid_late(detail: dict, year: int) -> dict:
    """Late-payment evidence from a GetbillDetails answer. `paid_late` is a payment dated on or
    after the bill's interest-begin date and nothing else (v2: interest paid with every payment
    dated earlier is flagged interest_without_late_payment, never counted as lateness). v3 keeps
    the late payments' dates (`late_payment_dates`, first / last_late_payment_on) for the bill
    history; `delinquent_from` is the interest-begin date."""
    begin = _dt(detail.get("interestBeginDate")) or delinquent_from(year)
    pays = sorted(d for d in (_dt(t.get("transactionCreationDate")) for t in detail.get("transactions") or []
                              if isinstance(t, dict) and str(t.get("transactionType") or "").upper() == "PAYMENT")
                  if d)
    last = _dt(detail.get("lastPaymentDate")) or (max(pays) if pays else None)
    interest = detail.get("interestPaid")
    interest = float(interest) if isinstance(interest, (int, float)) else 0.0
    late_pays = [d for d in pays if d >= begin]
    late = bool((last and last >= begin) or late_pays)
    out = {"paid_on": last.isoformat() if last else None, "interest_begin": begin.isoformat(),
           "interest_paid": round(interest, 2), "status": str(detail.get("statusType") or "").upper()
           or None, "paid_late": late, "delinquent_from": begin.isoformat()}
    if late:
        dates = sorted({d.isoformat() for d in late_pays} | ({last.isoformat()} if last and last >= begin else set()))
        out.update(late_payment_dates=dates[:4], first_late_payment_on=dates[0],
                   last_late_payment_on=dates[-1])
    if interest > 0 and not late:
        out["interest_without_late_payment"] = True
    if last is None:
        out["no_payment_on_bill"] = True
    return out


# ---------------------------------------------------------------------------
# fetching (per-run cache, tenant health)
# ---------------------------------------------------------------------------

_RUNS: "weakref.WeakKeyDictionary[Any, dict]" = weakref.WeakKeyDictionary()


def _run(client: Any) -> dict:
    try:
        return _RUNS.setdefault(client, {"cache": {}, "failures": {}, "dead": {}})
    except TypeError:                                   # not weak-referenceable: no sharing
        return {"cache": {}, "failures": {}, "dead": {}}


class TenantDown(RuntimeError):
    pass


async def _get_json(client: Any, url: str, tenant: str, *, health: bool = True) -> Any:
    """GET + parse, cached for the run. `health=False` (the bill HISTORY reads of v3: old bills the
    county may have purged) never counts a failure against the tenant: one unreadable old bill must
    not take every later row of the county out of the run."""
    run = _run(client)
    if url in run["cache"]:
        return run["cache"][url]
    if tenant in run["dead"]:
        raise TenantDown(run["dead"][tenant])
    try:
        text = await client.get_text(url, timeout=TIMEOUT_S,
                                     headers={"X-Tenant": tenant, "Accept": "application/json"})
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        if health:
            n = run["failures"][tenant] = run["failures"].get(tenant, 0) + 1
            why = f"{type(exc).__name__}: {str(exc)[:120]}"
            if n >= TENANT_MAX_FAILURES:
                run["dead"][tenant] = f"{n} failures this run, last {why}"
        raise
    run["failures"][tenant] = 0
    run["cache"][url] = data
    return data


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

_KEYS = ("payment_history", "reason", "url", "page_url", "tenant", "claim_county_differs", "tax_parcel", "tax_parcel_from", "board_parcel",
         "searched", "results_total", "latest_levy_year", "latest_delinquent_eligible_levy",
         "delinquent_by_year", "total_delinquent", "years_delinquent", "under_500", "de_minimis",
         "not_yet_delinquent_due", "deferred_by_year", "flags", "claimed_years", "claimed_bill",
         "bills_checked", "owner_match", "note", "error", "tenant_health", "address_relation",
         "address_binding", "address_matches", "address_pins", "followed_from_parcel",
         "followed_because", "address_owner_match", "history_from_levy", "history_bills_read",
         "history_complete", "late_levy_years", "late_payment_dates", "chronic_claim",
         "current_claim_basis", "tax_parcel_row_own", "owner_corroborated_by",
         "advertised_year", "advertised_matches", "advertised_pages")


def public_evidence(ev: dict) -> dict:
    return tc.pick(ev, _KEYS)


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, public_evidence(ev), source=SOURCE, version=VERSION,
                  verifier=_NAME)


async def verify(row: dict, client, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    tenant, blk = tenant_of(row)
    claimed = claimed_years(row, blk)
    ev: dict[str, Any] = {"tenant": tenant, "board_parcel": row.get("parcel_id"),
                          "claimed_years": claimed,
                          "claimed_bill": (blk or {}).get("bill_number")}
    if not tenant:
        return _res("unconfirmed", dict(ev, reason="no_bill_tenant"))
    slug = tenant.lower()
    ev["page_url"] = PAGE_URL.format(slug=slug)
    if slug != str(row.get("county") or "").strip().lower():
        ev["claim_county_differs"] = True      # the roll's row, geocoded into another county
    cands = parcel_candidates(row, tenant, blk)
    found_by_owner: Optional[str] = None
    if not cands:
        # A published tax list's row (no parcel, no bill number): one search by the owner's name,
        # and a parcel counts only when a bill of the advertised year carries BOTH that owner and
        # the advertised amount to the cent. Exactly one such parcel is then checked as usual.
        # The search URL carries the owner's name, so it is never put in the (public) evidence.
        adv = advertised_claim(row)
        if adv is None:
            return _res("unconfirmed", dict(ev, reason="parcel_unresolvable"))
        owner, year, amounts = adv
        ev["advertised_year"] = year
        q = owner_query(owner)
        if len(q) < 3:
            return _res("unconfirmed", dict(ev, reason="parcel_unresolvable"))
        url = SEARCH_URL.format(q=quote(q, safe=""), tenant=quote(tenant))
        results: list = []
        for page in range(OWNER_SEARCH_MAX_PAGES):
            try:
                # health=False: a failed name search is not held against the tenant, and its error
                # text (which can quote the URL, name included) is never kept for later rows
                payload = await _get_json(client, url.replace("pageIndex=0&", f"pageIndex={page}&"),
                                          tenant, health=False)
            except TenantDown:
                return _res("unconfirmed", dict(ev, reason="tenant_unhealthy"))
            except Exception as exc:  # noqa: BLE001
                return _res("unconfirmed", dict(ev, reason="fetch_failed", error=type(exc).__name__))
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                return _res("unconfirmed", dict(ev, reason="unreadable_answer"))
            results += payload["results"]
            # A full page: more may follow, so the next page is read (the page length decides,
            # not totalCount: measured on Hyde 2026-12-24, totalCount ran 1 to 6 above what came
            # back while the next page was empty, 27 / 26 / 0, and 319 / 100 / 100 when cut off).
            if len(payload["results"]) < SEARCH_PAGE_SIZE:
                break
        else:
            # still full after the last page read: one hit would not show it is the only one
            return _res("unconfirmed", dict(ev, reason="owner_lookup_truncated",
                                            advertised_pages=OWNER_SEARCH_MAX_PAGES))
        ev["advertised_pages"] = page + 1
        hits = advertised_parcels({"results": results}, owner, year, amounts)
        ev["advertised_matches"] = len(hits)
        if len(hits) != 1:
            return _res("unconfirmed", dict(ev, reason="owner_lookup_ambiguous" if hits else "owner_lookup_no_match"))
        found_by_owner = hits[0]
        cands = [(found_by_owner, "owner_and_advertised_amount")]

    bills: list[dict] = []
    searched = []
    for parcel, src in cands[:MAX_SEARCHES]:
        url = SEARCH_URL.format(q=quote(parcel, safe=""), tenant=quote(tenant))
        try:
            payload = await _get_json(client, url, tenant)
        except TenantDown as exc:
            return _res("unconfirmed", dict(ev, reason="tenant_unhealthy", url=url,
                                            tenant_health=str(exc)[:200]))
        except Exception as exc:  # noqa: BLE001
            return _res("unconfirmed", dict(ev, reason="fetch_failed", url=url,
                                            error=f"{type(exc).__name__}: {str(exc)[:160]}"))
        if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
            return _res("unconfirmed", dict(ev, reason="unreadable_answer", url=url))
        bills = bills_of(payload, parcel)
        searched.append({"parcel": parcel, "from": src, "bills": len(bills)})
        if bills:
            ev.update(url=url, tax_parcel=parcel, tax_parcel_from=src,
                      results_total=payload.get("totalCount"))
            break
    ev["searched"] = searched
    if not bills:
        return _res("unconfirmed", dict(ev, reason="parcel_not_found",
                                        url=SEARCH_URL.format(q=quote(cands[0][0], safe=""),
                                                              tenant=quote(tenant))))

    own, exact = row_parcel_ids(row, tenant, blk)
    if found_by_owner is not None:
        # the row's parcel by its owner and advertised bill: its own, though not an exact number
        own = own | {_key(found_by_owner)}
    res = await _decide(row, client, tenant, slug, bills, claimed, today, ev, can_follow=True,
                        own=own, exact=exact)
    return withdrawn_gate(row, res)


def withdrawn_gate(row: Any, res: VerificationResult) -> VerificationResult:
    """A withdrawn (or since restored) roll row's number came from a description. EVERY decisive
    answer about such a row (confirmed, and the harmful stale / refuted, which need no address on
    a row that has none) stands only when it was read on that number itself and the county's owner
    IS the row's owner (owner_match 'same'). An owner missing on either side, which contradicts
    nothing elsewhere, is not a match here; neither is a parcel followed by address nor the board
    parcel. Otherwise unconfirmed, the evidence kept. Decided on the ROW, not on the evidence: a
    follow rewrites tax_parcel_from."""
    if res.verdict not in ("confirmed", "stale", "refuted") or withdrawn_roll_parcel(row) is None:
        return res
    ev = res.evidence if isinstance(res.evidence, dict) else {}
    if ev.get("tax_parcel_from") != WITHDRAWN_FROM or "followed_from_parcel" in ev:
        return _res("unconfirmed", dict(ev, reason="withdrawn_row_not_read_on_its_roll_parcel",
                                        note=f"was {res.verdict}"))
    if ev.get("owner_match") == "same":
        return res
    return _res("unconfirmed", dict(ev, reason="withdrawn_parcel_owner_not_same", note=f"was {res.verdict}"))


def _set_binding(ev: dict, how: str) -> None:
    """Record how the parcel was bound to the row's address; a followed parcel stays "followed"."""
    if "followed_from_parcel" not in ev:
        ev["address_binding"] = how


def _addresses(bills: list[dict]) -> list[str]:
    """The parcel's CURRENT property address(es): those on its newest tax year's bills (v4). An
    older bill of the same parcel can carry the owner's MAILING address in the property-address
    field (Henderson 9935114: its 2024-2026 bills read 2014 PACE MOUNTAIN RD, its older ones
    38 MACEDONIA RD and others): that is not an address the parcel has today, and binding a row
    to it was how 38 Macedonia Rd got the neighbouring parcel's balance."""
    if not bills:
        return []
    top = max(b["year"] for b in bills)
    return list(dict.fromkeys(b["address"] for b in bills if b.get("address") and b["year"] == top))


def _candidates(payload: dict, addr: Any) -> dict[str, str]:
    """{parcelId: property address} of the parcels in an ADDRESS search answer that have a bill at
    the row's address (address_relation 'match'), any year. Only candidates: the answer holds just
    the bills whose text matched the query, so a parcel whose older bills carried the address (as
    the owner's mailing address) shows up here though its current address is another one. _bind
    reads each candidate's own bills to see its CURRENT address (_addresses)."""
    out: dict[str, str] = {}
    for r in payload.get("results") or []:
        if not isinstance(r, dict) or not r.get("parcelId"):
            continue
        if tc.address_relation(addr, r.get("propertyAddress1") or r.get("propertyAddress")) == "match":
            out.setdefault(str(r["parcelId"]), r.get("propertyAddress1") or "")
    return out


async def _bind(row: dict, client, tenant: str, parcel: str, bills: list[dict], ev: dict,
                *, can_follow: bool, own: bool = True) -> tuple[str, Any]:
    """Does the parcel checked carry the row's address? ("ok", None), ("follow", parcel) or
    ("unconfirmed", reason); see ADDRESS BINDING in the module docstring. `own`: the parcel's
    number is one the row itself carries (row_parcel_ids). A parcel that is not the row's own
    (a roll block merged in from another parcel) is bound only by an address match: with nothing
    to compare, or nothing found, it is `roll_block_unbound` (v4)."""
    query = tc.address_query(row.get("street_address"))
    if query is None:
        if not own:
            return "unconfirmed", "roll_block_unbound"
        _set_binding(ev, "no_row_address")
        return "ok", None
    addr = row.get("street_address")
    rels = {tc.address_relation(addr, a) for a in _addresses(bills)}
    rel = "match" if "match" in rels else "conflict" if "conflict" in rels else "unknown"
    ev["address_relation"] = rel
    if rel == "match":
        _set_binding(ev, "bill_address")
        return "ok", None
    url = SEARCH_URL.format(q=quote(query, safe=""), tenant=quote(tenant))
    try:
        payload = await _get_json(client, url, tenant)
    except TenantDown:
        return "unconfirmed", "tenant_unhealthy"
    except Exception as exc:  # noqa: BLE001
        ev["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return "unconfirmed", "address_search_failed"
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return "unconfirmed", "address_search_unreadable"
    cands = _candidates(payload, addr)
    if rel == "unknown" and any(tc.alnum(c) == tc.alnum(parcel) for c in cands):
        # the parcel's current address cannot be read (no usable number) and an older bill of it
        # carries the row's: nothing contradicts, the older bill is the only address it ever had
        ev["address_matches"] = len(cands)
        _set_binding(ev, "address_search")
        return "ok", None
    # a candidate carries the address only TODAY: read its own bills (cached for the run)
    carry: dict[str, str] = {}
    for pid in [c for c in cands if tc.alnum(c) != tc.alnum(parcel)][:MAX_ADDRESS_CANDIDATES]:
        purl = SEARCH_URL.format(q=quote(pid, safe=""), tenant=quote(tenant))
        try:
            ppay = await _get_json(client, purl, tenant)
        except TenantDown:
            return "unconfirmed", "tenant_unhealthy"
        except Exception as exc:  # noqa: BLE001
            ev["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            return "unconfirmed", "address_search_failed"
        pbills = bills_of(ppay, pid) if isinstance(ppay, dict) else []
        now = _addresses(pbills)
        if any(tc.address_relation(addr, a) == "match" for a in now):
            carry[pid] = cands[pid]
    ev["address_matches"] = len(carry)
    if carry:
        if can_follow and len(carry) == 1:
            return "follow", next(iter(carry))      # _decide: account_choice() says if it decides
        ev["address_pins"] = sorted(carry)[:4]
        return "unconfirmed", "address_parcel_mismatch"
    if rel == "conflict":                           # the county names another address and no
        return "unconfirmed", "address_not_found"   # parcel carries the row's (v3: own reason)
    if not own:                           # a merged block, nothing ties it to the row (v4)
        return "unconfirmed", "roll_block_unbound"
    _set_binding(ev, "unverified")        # the county's address has no usable number
    return "ok", None


def owner_gate(ev: dict, parcel: str, exact: frozenset) -> Optional[str]:
    """None when the bills' owner may stand behind `confirmed`; else the unconfirmed reason. The
    owner CATEGORY (ev["owner_match"]: tc.owner_category over the delinquent bills' and the latest
    bill's owners) 'same' or unknown passes. 'different' / 'partial' pass only with an EXACT parcel
    number (module doc; row_parcel_ids), recorded as owner_corroborated_by pin_exact."""
    cat = ev.get("owner_match")
    if cat in (None, "same"):
        return None
    if _key(parcel) in exact:
        ev["owner_corroborated_by"] = "pin_exact"
        return None
    return "bill_owner_differs" if cat == "different" else "bill_owner_partial"


async def _decide(row: dict, client, tenant: str, slug: str, bills: list[dict], claimed: list[int],
                  today: date, ev: dict, *, can_follow: bool, own: frozenset = frozenset(),
                  exact: frozenset = frozenset()) -> VerificationResult:
    latest = bills[0]
    ev["latest_levy_year"] = latest["year"]
    delinquent: dict[int, float] = {}
    current: dict[int, float] = {}
    deferred: dict[int, float] = {}
    flags: set[str] = set()
    owed_owners: list[Any] = []
    for b in bills:
        if b["due"] <= 0:
            continue
        if b["status"] == "DEFERRED":
            deferred[b["year"]] = round(deferred.get(b["year"], 0.0) + b["due"], 2)
        elif b["status"] == "UNPAID" and is_eligible(b["year"], today):
            delinquent[b["year"]] = round(delinquent.get(b["year"], 0.0) + b["due"], 2)
            flags.update(b["flags"])
            owed_owners += b["owners"]
        elif b["status"] == "UNPAID":
            current[b["year"]] = round(current.get(b["year"], 0.0) + b["due"], 2)
    # the owner the bills name: the unpaid (delinquent) bills' owners as well as the latest bill's
    # (a parcel sold since still has the old owner on the old unpaid bill)
    ev["owner_match"] = tc.owner_category(row.get("owner_name"), [*latest["owners"], *owed_owners])
    ev["delinquent_by_year"] = {str(y): a for y, a in sorted(delinquent.items(), reverse=True)}
    ev["total_delinquent"] = tc.money_total(delinquent)
    ev["years_delinquent"] = len(delinquent)
    ev["not_yet_delinquent_due"] = {str(y): a for y, a in sorted(current.items(), reverse=True)}
    if deferred:
        ev["deferred_by_year"] = {str(y): a for y, a in sorted(deferred.items(), reverse=True)}
    if flags:
        ev["flags"] = sorted(flags)

    # Is this the parcel the row is about? (v4: before ANY verdict, confirmed included.)
    parcel = ev.get("tax_parcel") or ""
    ev["tax_parcel_row_own"] = _key(parcel) in own
    if delinquent and _key(parcel) in exact:
        # The row's own parcel NUMBER matches exactly (the roll's own row, the land-records REID,
        # the board parcel_id): the bills are the row's whatever address the county printed on
        # them. The PTS property-address field is often the owner's mailing address (Guilford,
        # Pitt, old Madison bills), so for `confirmed` it is recorded, never a veto. The harmful
        # answers (stale / refuted) still need the address (below).
        a_now = _addresses(bills)
        if tc.address_query(row.get("street_address")):
            rels = {tc.address_relation(row.get("street_address"), a) for a in a_now}
            ev["address_relation"] = ("match" if "match" in rels else "conflict"
                                      if "conflict" in rels else "unknown")
        _set_binding(ev, "parcel_number")
        action, what = "ok", None
    else:
        action, what = await _bind(row, client, tenant, parcel, bills, ev, can_follow=can_follow,
                                   own=ev["tax_parcel_row_own"])
    if action == "follow":
        url = SEARCH_URL.format(q=quote(what, safe=""), tenant=quote(tenant))
        try:
            payload = await _get_json(client, url, tenant)
            bills2 = bills_of(payload, what) if isinstance(payload, dict) else []
        except Exception as exc:  # noqa: BLE001
            ev["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
            return _res("unconfirmed", dict(ev, reason="address_parcel_fetch_failed"))
        if not bills2:
            return _res("unconfirmed", dict(ev, reason="address_parcel_unreadable"))
        # v3: the address account decides only with PROOF the row's own parcel is the wrong one
        # when the county names a REAL other address for it (tc.account_choice); a county address
        # with no usable number contradicts nothing
        owner_addr = tc.owner_category(row.get("owner_name"), bills2[0]["owners"])
        if not tc.needs_proof(row.get("street_address"), _addresses(bills)):
            choice, why = "follow", "parcel_names_no_usable_address"
        else:
            # a resolver attached the board parcel, or the roll block merged in through it (v4:
            # the merged block is not a number the row carries, so it is as much a guess)
            from_guess = (ev.get("tax_parcel_from") == "board_parcel"
                          or (ev.get("tax_parcel_from") == "roll_block" and not ev["tax_parcel_row_own"]))
            choice, why = tc.account_choice(
                own_retired=False, resolved=tc.parcel_resolved(row) and from_guess,
                own_owner=ev.get("owner_match"), address_owner=owner_addr)
        if choice == "ambiguous":
            return _res("unconfirmed", dict(ev, reason=why, address_pins=[what],
                                            address_owner_match=owner_addr))
        ev2 = {k: ev.get(k) for k in ("tenant", "board_parcel", "claimed_years", "claimed_bill",
                                      "page_url", "searched", "claim_county_differs")}
        ev2.update(url=url, tax_parcel=what, tax_parcel_from="address_search",
                   followed_from_parcel=parcel, address_binding="followed",
                   followed_because=why, results_total=payload.get("totalCount"))
        return await _decide(row, client, tenant, slug, bills2, claimed, today, ev2,
                             can_follow=False, own=own, exact=exact)
    if action == "unconfirmed":
        return _res("unconfirmed", dict(ev, reason=what))

    if delinquent:
        ev["under_500"] = ev["total_delinquent"] < 500
        ev["de_minimis"] = ev["total_delinquent"] < tc.DE_MINIMIS
        why_not = owner_gate(ev, parcel, exact)
        if why_not:
            return _res("unconfirmed", dict(ev, reason=why_not))
        return _res("confirmed", ev)

    # nothing owed today and the parcel is the row's: stale / refuted / unconfirmed from its history

    last_ok = latest_eligible(today)
    if latest["year"] < last_ok:
        return _res("unconfirmed", dict(ev, reason="parcel_record_ended",
                                        latest_delinquent_eligible_levy=last_ok))
    if any(is_eligible(y, today) for y in deferred):
        return _res("unconfirmed", dict(ev, reason="only_deferred_balance"))

    # Was it ever delinquent (paid late since) or not (paid on time)? Two claims, judged apart
    # (_tax_common, TWO CLAIMS): the CURRENT one on the claimed years' bills (else the latest
    # delinquent-eligible ones), the CHRONIC one on every paid bill from levy HISTORY_FROM_LEVY on.
    def rank(b: dict) -> tuple:          # the claimed bill first, else the year's largest bill
        orig = b["original"] if isinstance(b["original"], (int, float)) else 0.0
        return (b["bill"] == ev.get("claimed_bill"), float(orig))

    paid: dict[int, dict] = {}
    for b in bills:
        if b["status"] != "PAID" or not b["id"] or not is_eligible(b["year"], today):
            continue
        if b["year"] not in paid or rank(b) > rank(paid[b["year"]]):
            paid[b["year"]] = b
    # the decision years first (the claimed ones, then the 2 latest eligible), then the history
    order = [y for y in claimed if y in paid]
    for y in sorted(paid, reverse=True)[:2]:
        if y not in order:
            order.append(y)
    decision = order[:MAX_BILL_CHECKS]
    claimed_set = set(claimed)
    extra = sorted((y for y in paid if y not in decision
                    and (y >= tc.HISTORY_FROM_LEVY or y in claimed_set)), reverse=True)
    todo = (decision + extra)[:tc.MAX_HISTORY_BILLS]
    truncated = len(decision) + len(extra) > len(todo)
    checked = []
    for i, y in enumerate(todo):
        b = paid[y]
        durl = DETAIL_URL.format(bill_id=quote(b["id"]), tenant=quote(tenant))
        try:
            d = await _get_json(client, durl, tenant, health=i < len(decision))
            if not isinstance(d, dict) or not d.get("statusType"):
                raise ValueError("not a bill")
        except Exception as exc:  # noqa: BLE001
            checked.append({"year": y, "bill": b["bill"], "url": durl,
                            "error": f"{type(exc).__name__}: {str(exc)[:100]}"})
            continue
        late = paid_late(d, y)
        if i >= len(decision):                     # history only: the fields the history needs
            late = {k: late[k] for k in ("paid_late", "paid_on", "late_payment_dates",
                                         "last_late_payment_on", "delinquent_from") if k in late}
            checked.append({"year": y, "bill": b["bill"], **late})
        else:
            checked.append({"year": y, "bill": b["bill"], "url": durl,
                            "page_url": BILL_PAGE_URL.format(slug=slug, bill_id=b["id"]), **late})
    ok = [c for c in checked if "error" not in c]
    late_years = {c["year"]: c for c in ok if c["paid_late"]}
    complete = not truncated and len(ok) == len(checked)
    ev["bills_checked"] = checked
    ev["payment_history"] = ph.public_block(
        [{"year": c["year"], "paid_on": c.get("paid_on"), "status": c.get("status")} for c in checked])
    ev.update(history_from_levy=tc.HISTORY_FROM_LEVY, history_bills_read=len(ok),
              history_complete=complete, late_levy_years=sorted(late_years),
              late_payment_dates={str(y): late_years[y]["late_payment_dates"]
                                  for y in sorted(late_years)},
              chronic_claim=tc.history_claims(late_years, complete))
    first_seen = tc.first_seen_date(row)
    dchecks = checked[:len(decision)]
    claimed_late = sorted(c["year"] for c in ok if c["paid_late"] and c["year"] in claimed_set)
    decision_late = sorted(c["year"] for c in dchecks if c.get("paid_late"))
    seen_late = sorted(c["year"] for c in ok if c["paid_late"] and tc.paid_after_seen(
        first_seen, date.fromisoformat(c["delinquent_from"]), c.get("last_late_payment_on")))
    if claimed_late or decision_late or seen_late:
        ev["current_claim_basis"] = ("claimed_year_paid_late" if claimed_late
                                     else "latest_year_paid_late" if decision_late
                                     else "paid_late_after_first_seen")
        return _res("stale", ev)
    if not checked:
        return _res("unconfirmed", dict(ev, reason="no_paid_bill_to_check"))
    if all("error" in c for c in dchecks):
        return _res("unconfirmed", dict(ev, reason="bill_details_unreadable"))
    if any(c.get("interest_without_late_payment") for c in dchecks):
        return _res("unconfirmed", dict(ev, reason="interest_without_late_payment"))
    if any(c.get("no_payment_on_bill") for c in dchecks):
        return _res("unconfirmed", dict(ev, reason="no_payment_on_bill"))
    if current:
        ev["note"] = "only the current levy is unpaid; it is not delinquent yet"
    ev["current_claim_basis"] = ("claimed_years_on_time" if claimed_set & set(decision)
                                 else "latest_year_on_time")
    return _res("refuted", ev)
