"""Burke and Cleveland County NC -- Sturgis/Avalon "Wildfire" tax-bill records API.

Same vendor, same CloudFront host and request/response shape as the sibling
``counties_nc.rutherford_wildfire_tax`` (``POST {host}/data/{client_id}/Wildfire/Records``,
``SearchToken`` paging, ``Status=Unpaid``/``Type=Property``/``Years={...}`` facets, one bill
per ``AbstractType=="REI"`` record) -- this module reuses that file's proven, unit-tested pure
helpers (``_money``, ``_clean``, ``_owner_name``, ``_flag_labels``, ``_mailing``,
``_slim_line_items``, ``_post_page``, ``WildfireWall``/``WildfireNotJson``, the robots guard)
rather than re-deriving them, and adds only what differs: two counties instead of one, and a
real (not just boolean) read of payment history.

WHY THIS EXISTS (owner directive via a peer session, 2026-12-22, following
docs/DONE_LEDGER.md's own "hermes t_cc781f94, t_19711383" row).
    Hermes confirmed live, from our VMs (not the Mac, whose address CloudFront blocks for
    this client_id -- opposite of Rutherford's own IP block, which blocks the VM and clears
    the Mac): a PLAIN, unauthenticated POST to this same CloudFront host answers 200 JSON
    for Burke (client_id bb2e889d-95bf-4ca1-910b-95ea9735283a) and Cleveland (client_id
    94aeb7e4-5fff-44a7-b769-1915d874aff2) with NO token and NO reCAPTCHA server-side -- the
    rendered page's Disclaimer checkbox is client-side only. So this is ordinary lane work,
    the same plain-httpx shape rutherford_wildfire_tax.py already uses, not the nodriver-
    bypass shape nc_avalon_tax.py needs for Lincoln's own CloudFront distribution (confirmed
    403 to Playwright there) -- no stealth browser, no CAPTCHA solve, anywhere in this file.

RUNS ON THE VM, NOT THE MAC. Rutherford's own file carries ``mac_only = True`` because ITS
    client_id's CloudFront distribution blocks the VM's datacenter IP and clears the Mac's
    residential one. Burke/Cleveland's distribution does the reverse (confirmed by Hermes from
    a VM; unconfirmed, and very possibly still blocked, from the Mac -- not tested here on
    purpose, to avoid burning a real request proving what Hermes already proved safely). There
    is no existing "vm_only" flag in base_scraper/main.py to mirror mac_only with, so this
    module instead defaults OFF everywhere (``ENABLED`` below, gated on an env var) and is
    driven by ``scripts/backfill_burke_cleveland_wildfire_tax.py`` run by hand on the VM, the
    same standalone-script shape every other new-source VM backfill in this codebase uses
    (e.g. ``backfill_mecklenburg_tax.py``, ``backfill_bertie_webtaxpay.py``) -- main.py's own
    Mac-driven run never attempts this source and never logs a wall for it.

PAYMENT HISTORY -- READ FOR REAL, NOT JUST A BOOLEAN (the actual ask here).
    rutherford_wildfire_tax.py and nc_avalon_tax.py both only ever recorded
    ``has_payment_history`` as a true/false flag: neither ever captured a real POPULATED
    ``FilePaymentHistory``/``Payment.PaymentLog`` sample to know its field names, so neither
    tried to parse one. ``_payment_entries()`` below is a best-effort, defensive reader: it
    tries several plausible key spellings (``Date``/``PaymentDate``/``TransDate``/
    ``EffectiveDate`` for when; ``PayerName``/``PaidBy``/``Payer``/``ReceivedFrom``/``Name``
    for who) and keeps only entries where at least one of date or payer actually resolved --
    it never fabricates a field from an unmatched key. This is written to be corrected against
    a REAL populated sample the first time the live VM sweep below actually surfaces one
    (Burke/Cleveland's much larger delinquent universe, 42,659 + 70,239 bills per Hermes's own
    facet count, makes a partially-paid bill far more likely to turn up than in Rutherford's
    5-PIN canary). The training material (DPA per-file notes) treats "who paid last, and
    when" as a prime distress tell -- a payer whose name differs from the owner on record, or
    payments stopping at a point in time, are the signals it names.

CLEVELAND'S OWN CAVEATS (Hermes, same ledger row) NEED NO SPECIAL-CASING HERE:
    ``isDelinquent`` is False on every Cleveland row -- irrelevant, since this module (like
    Rutherford's) never reads that field; it already determines delinquency the honest way,
    from the Years facet excluding the current not-yet-due bill year (``_delinquent_years``,
    reused unchanged). Cleveland can carry two bills in one year -- also already fine, since
    the per-parcel aggregation sums every bill for a year, with no one-bill-per-year
    assumption anywhere in the shared rollup.

SCALE: a BULK sweep by the Unpaid/Years facets (Hermes's own recommendation, confirmed safe
    and cheap: ~50 requests at 0.2-0.5s each cost $0 with no throttling seen), never a per-
    parcel ``value=`` search -- that search is SUBSTRING, not exact, without a ParcelNumber-
    only filter the vendor does not expose, so it is unreliable for a sweep and is not used.

POLITENESS: identical knobs to rutherford_wildfire_tax.py (one request at a time, a real
    browser Accept header, Retry-After honoured, a 403 or challenge page ABORTS the whole
    county's sweep rather than being probed around -- the owner's compliance line, not mine
    to loosen). ``BURKE_CLEVELAND_WILDFIRE_DELAY_S`` adds politeness on top of the shared
    client's own per-host spacing, default 0.3s (slightly more cautious than Rutherford's
    0.25s, since this CDN distribution has not been run against at volume before).
"""
from __future__ import annotations

import asyncio
import datetime
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Iterable

import structlog

from ...base_scraper import BaseScraper
from ...http_client import client
from ...models import Listing, ListingType, PropertyKind
from .rutherford_tax import _split_situs
from .rutherford_wildfire_tax import (
    DEFAULT_API_HOST,
    WildfireNotJson,
    WildfireWall,
    _bill_year,
    _clean,
    _delinquent_years,
    _flag_labels,
    _mailing,
    _money,
    _owed_money,
    _owner_name,
    _parse_wildfire_timestamp,
    _post_page,
    _robots_blocks,
    _robots_strict,
    _slim_line_items,
)

log = structlog.get_logger()

#: Off everywhere by default -- see "RUNS ON THE VM, NOT THE MAC" above. The VM backfill
#: script sets this before import.
ENABLED = os.environ.get("BURKE_CLEVELAND_WILDFIRE_TAX", "").strip().lower() in ("1", "true", "yes")

#: client_id confirmed live by Hermes (hermes t_cc781f94, t_19711383, docs/DONE_LEDGER.md),
#: same CloudFront host every Avalon/Wildfire county in this codebase uses.
COUNTIES: dict[str, dict[str, str]] = {
    "Burke": {"client_id": "bb2e889d-95bf-4ca1-910b-95ea9735283a"},
    "Cleveland": {"client_id": "94aeb7e4-5fff-44a7-b769-1915d874aff2"},
}

PAGE_SIZE = 20
MAX_PAGES_PER_YEAR = int(os.environ.get("BURKE_CLEVELAND_WILDFIRE_MAX_PAGES", "500"))
YEARS_BACK = int(os.environ.get("BURKE_CLEVELAND_WILDFIRE_YEARS", "10"))
EXTRA_DELAY_S = float(os.environ.get("BURKE_CLEVELAND_WILDFIRE_DELAY_S", "0.3"))
RETRY_AFTER_CAP_S = 300.0
MAX_TOKEN_REMINTS = 2

_REPO = Path(__file__).resolve().parents[4]
RESUME_MAX_AGE_H = float(os.environ.get("BURKE_CLEVELAND_WILDFIRE_RESUME_H", "72"))
CACHE_MAX_AGE_H = float(os.environ.get("BURKE_CLEVELAND_WILDFIRE_CACHE_H", "12"))
SHORTFALL_WARN = 0.98

_FLAG_ADVERTISED = "ADVERTISED"
_FLAG_OUTSIDE_FIRM = "OUTSIDE LAW"
_FLAG_DELINQUENT = "DELINQUENT"


# --------------------------------------------------------------------------- #
# payment history -- best-effort, see module docstring
# --------------------------------------------------------------------------- #

_DATE_KEYS = ("Date", "PaymentDate", "TransDate", "TransactionDate", "TransactionCreateDate",
              "EffectiveDate", "PaidDate")
_PAYER_KEYS = ("PayerName", "PaidBy", "Payer", "ReceivedFrom", "Name", "RemitterName")
_AMOUNT_KEYS = ("Amount", "PaymentAmount", "AmountPaid", "PaidAmount", "Total")
#: plausible keys a populated FilePaymentHistory/PaymentLog might nest its entry list under,
#: if it is a dict rather than a bare list (both seen as {} when EMPTY in the fixture, and NOW
#: CONFIRMED LIVE 2026-12-22 from Burke: FilePaymentHistory itself is a dict keyed by an
#: arbitrary PaymentKey id, each value one payment -- PaidBy/PaidAmount/TransactionCreateDate,
#: all already covered by the key lists above -- which is the third shape _entries_from()
#: checks for below, not one of these named containers. Keeping this list too in case some
#: other county's PaymentLog nests its own list under one of these names instead.
_LIST_CONTAINER_KEYS = ("Payments", "History", "Log", "Items", "Entries", "Records")


def _first_of(entry: dict, keys: tuple[str, ...]) -> Any:
    for k in keys:
        v = entry.get(k)
        if v not in (None, ""):
            return v
    return None


def _entry_from_dict(e: dict) -> dict | None:
    date_v = _clean(_first_of(e, _DATE_KEYS))
    # FilePaymentHistory's TransactionCreateDate (and any other date key sharing its exact
    # MMDDYYYY HH:MM:SS shape) is normalized to an ISO date -- confirmed live 2026-12-22,
    # Burke: a raw, un-normalized "09282026 15:05:05" sorts lexically BEFORE "09152026..."
    # once a payment history ever crosses a month or year boundary (e.g. December then
    # January), which would silently pick the wrong payment as "latest". A date already in
    # another shape (e.g. Payment.Date's "2026-03-14") is left as-is.
    if date_v:
        ts = _parse_wildfire_timestamp(date_v)
        if ts is not None:
            date_v = ts.date().isoformat()
    payer_v = _clean(_first_of(e, _PAYER_KEYS))
    if not date_v and not payer_v:
        return None
    return {"date": date_v, "payer": payer_v, "amount": _owed_money(_first_of(e, _AMOUNT_KEYS))}


def _entries_from(value: Any) -> list[dict]:
    """A FilePaymentHistory/PaymentLog value, in any of three shapes now seen or
    anticipated: a bare list of entry dicts; a dict keyed by an arbitrary id (Burke's real
    PaymentKey, confirmed live 2026-12-22) whose VALUES are the entry dicts; or a dict that
    nests a list of entries under one of a few plausible container names. Checked in that
    order: a dict only falls through to "is this itself one entry" once neither of the
    other two readings finds anything, so a real id-keyed history (whose own keys never
    match a date/payer field name) is never mistaken for a single entry with no date."""
    out: list[dict] = []
    if isinstance(value, list):
        for e in value:
            if isinstance(e, dict):
                hit = _entry_from_dict(e)
                if hit:
                    out.append(hit)
        return out
    if not isinstance(value, dict) or not value:
        return out
    for k in _LIST_CONTAINER_KEYS:
        v = value.get(k)
        if isinstance(v, list):
            out.extend(_entries_from(v))
    if out:
        return out
    if all(isinstance(v, dict) for v in value.values()):
        for v in value.values():
            hit = _entry_from_dict(v)
            if hit:
                out.append(hit)
        return out
    hit = _entry_from_dict(value)
    if hit:
        out.append(hit)
    return out


def _payment_entries(rec: dict) -> list[dict]:
    """Every real payment this bill's record names.

    CONFIRMED LIVE 2026-12-22 (Burke, a real $76.69 part-payment on an otherwise-Unpaid
    bill): ``Payment.Date``/``Amount`` ARE populated on a paid-against bill, but
    ``Payment.PayerName`` stayed null on that same real record -- the payer's actual name
    lives one level down, in ``FilePaymentHistory`` (a dict keyed by an opaque PaymentKey
    id, each value one payment: ``PaidBy``/``PaidAmount``/``TransactionCreateDate``/
    ``CheckNumber``/``ProcessedBy``). So both are read, and both matter: ``Payment`` for a
    quick date/amount even when the payer never resolves, ``FilePaymentHistory`` for the
    payer name itself, which is the actual "who paid, and does it match the owner" tell the
    training material calls for. ``Payment.PaymentLog`` is also read (unseen populated so
    far; kept defensive). Never guesses a field from a key it does not recognise -- an entry
    with neither a date nor a payer resolves to nothing and is dropped, not fabricated."""
    out: list[dict] = []
    payment = rec.get("Payment") or {}
    direct = _entry_from_dict(payment)
    if direct:
        out.append(direct)
    out.extend(_entries_from(rec.get("FilePaymentHistory")))
    out.extend(_entries_from(payment.get("PaymentLog")))
    # De-dupe exact repeats (the direct Payment reading can coincide with a PaymentLog entry
    # that is really the same payment restated).
    seen: set[tuple] = set()
    deduped: list[dict] = []
    for e in out:
        key = (e.get("date"), e.get("payer"), e.get("amount"))
        if key in seen:
            continue
        seen.add(key)
        deduped.append(e)
    return deduped


# --------------------------------------------------------------------------- #
# records -> listings (per county)
# --------------------------------------------------------------------------- #

#: street-suffix word a real SitusAddress.Line1 is expected to carry, long or short form.
#: Kept in sync by hand with owner_compare.py's scratchpad copy of the same table
#: (2026-12-23 personal-property-tag fault); not imported from there since that module is
#: a diagnostics scratchpad, not a committed dependency of the scraper.
_STREET_SUFFIX_WORDS = frozenset("""
    STREET ST AVENUE AVE BOULEVARD BLVD DRIVE DR LANE LN ROAD RD COURT CT CIRCLE CIR
    PLACE PL TRAIL TRL TR PARKWAY PKWY HIGHWAY HWY TERRACE TER SQUARE SQ EXTENSION EXT
    HEIGHTS HTS CROSSING XING JUNCTION JCT MOUNTAIN MTN LOOP WAY
""".split())
_YEAR_PREFIX_RE = re.compile(r"^\s*(19|20)\d{2}\s")


def _looks_like_personal_property_tag(situs_line1: str | None) -> bool:
    """True for a SitusAddress.Line1 shaped like a manufactured-home/vehicle tax tag
    ("1983 FLEETWOOD / 00014 00070", "1987 CHEV / CAMARO") rather than a street address:
    a model-year-shaped prefix with no recognizable street-suffix word anywhere in the
    string. Confirmed live 2026-12-23 against stored Cleveland bill data
    (data/avalon_cleveland_wildfire_bills.jsonl): 107 of 1,623 Cleveland parcels carry at
    least one bill matching this shape, sharing a ParcelNumber with a real-estate bill on
    84 of them (parcel 30538 is the canonical example -- a real-estate bill at "2736 LOUISE
    DR" and a personal-property bill at "1983 FLEETWOOD / 00014 00070" for the SAME parcel,
    same owner, same year, both currently summed into one tax_owed total)."""
    if not situs_line1 or not _YEAR_PREFIX_RE.match(situs_line1):
        return False
    toks = re.sub(r"[^A-Z0-9 ]+", " ", situs_line1.upper()).split()
    return not any(t in _STREET_SUFFIX_WORDS for t in toks)


def _is_real_estate(rec: dict, county: str | None = None) -> bool:
    """True for a record this county's own data marks real estate, OR (confirmed live
    2026-12-22, Cleveland) one this deployment names no AbstractType for AT ALL -- every one
    of 985 sampled Cleveland records had AbstractType=None, 208/800 (26%) of them still real
    parcels with a real ParcelNumber and a real street SitusAddress (personal property, by
    contrast, has no ParcelNumber and a tag/schedule-shaped SitusAddress like "1999 OAKWOOD
    / 00028 00070"). Burke, which DOES set AbstractType, is unaffected: a record with
    AbstractType populated to anything other than REI is excluded here regardless of its
    ParcelNumber, exactly as before. Without this, every single Cleveland record was silently
    dropped (0 parcels from a real, non-empty, HTTP-200 sweep) despite genuine real-estate
    bills being present -- the caller's own ParcelNumber-non-empty check still does the real
    gating when AbstractType can't.

    2026-12-23 ADDITION (personal-property-tag fault, found via owner_mailing comparison
    work on Cleveland): the "personal property has no ParcelNumber" half of the claim above
    does not hold universally -- live-confirmed via stored bill data that some Cleveland
    manufactured-home/vehicle bills DO carry a real ParcelNumber, the SAME one as the land
    parcel's own real-estate bill (county taxes the mobile home and the land it sits on
    under one parcel number). Those records were passing this filter and polluting the
    per-parcel aggregate's owner/situs/tax_owed. For a Cleveland record (AbstractType empty,
    where the REI check above can't help), also reject one whose own SitusAddress.Line1
    looks like a personal-property tag. Burke's unaffected: it never reaches this branch,
    since its real AbstractType already resolves the REI check above."""
    at = (rec.get("AbstractType") or "").strip().upper()
    if at == "REI":
        return True
    if at:
        return False
    # AbstractType is empty/absent -- the pre-existing Cleveland fallback, now guarded
    # against personal-property bills for the one county known to need it.
    if county and county.strip().lower() == "cleveland":
        situs_line1 = (rec.get("SitusAddress") or {}).get("Line1")
        if _looks_like_personal_property_tag(situs_line1):
            return False
    return True


def _records_to_listings(records: Iterable[dict], county: str, source_url: str, slug: str) -> list[Listing]:
    """Fold raw Wildfire records into one Listing per parcel. Same REI-only / AmountDue-only
    gate as rutherford_wildfire_tax._records_to_listings, parametrized by county name, plus
    the AbstractType-absent fallback _is_real_estate() above."""
    agg: dict[str, dict[str, Any]] = {}
    seen_bills: set[str] = set()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        if not _is_real_estate(rec, county):
            continue
        parcel = _clean(rec.get("ParcelNumber"))
        if not parcel:
            continue
        owed = _owed_money((rec.get("Values") or {}).get("AmountDue"))
        if not owed:
            continue
        bill_key = _clean(rec.get("IDHash")) or _clean(rec.get("Bill"))
        if bill_key:
            if bill_key in seen_bills:
                continue
            seen_bills.add(bill_key)
        year = _bill_year(rec)
        a = agg.setdefault(parcel, {
            "owed": 0.0, "years": set(), "bills": [], "flags": set(),
            "newest": None, "newest_year": -1, "by_year": {}, "payments": [],
        })
        a["owed"] += owed
        if isinstance(year, int):
            a["years"].add(year)
            yd = a["by_year"].setdefault(year, {
                "year": year, "amount_due": 0.0, "original_due": 0.0,
                "bills": [], "flags": set(), "line_items": []})
            yd["amount_due"] += owed
            yd["original_due"] += _owed_money((rec.get("Values") or {}).get("OriginalAmountDue")) or 0.0
            if _clean(rec.get("Bill")):
                yd["bills"].append(_clean(rec.get("Bill")))
            yd["flags"].update(_flag_labels(rec))
            yd["line_items"].extend(_slim_line_items(rec))
        bill = _clean(rec.get("Bill"))
        if bill:
            a["bills"].append(bill)
        a["flags"].update(_flag_labels(rec))
        a["payments"].extend(_payment_entries(rec))
        yr = year if isinstance(year, int) else -1
        if yr >= a["newest_year"]:
            a["newest_year"], a["newest"] = yr, rec

    out: list[Listing] = []
    now = datetime.datetime.utcnow()
    for parcel, a in agg.items():
        rec = a["newest"] or {}
        owed = round(a["owed"], 2)
        owner = _owner_name(rec)
        situs_raw = _clean((rec.get("SitusAddress") or {}).get("Line1"))
        street, city, zipc, situs_legal = _split_situs(situs_raw or "")
        vacant_lot = bool(street and __import__("re").match(r"^0+\s+\S", street))
        if vacant_lot:
            street = None
        legal = _clean(rec.get("Description")) or situs_legal
        flags = sorted(a["flags"])
        advertised = any(_FLAG_ADVERTISED in f for f in flags)
        outside_firm = any(_FLAG_OUTSIDE_FIRM in f for f in flags)
        real_value = _money((rec.get("Values") or {}).get("RealValue"))
        market = real_value if (real_value and 1000 <= real_value <= 20_000_000) else None
        acres = None
        try:
            acres = float(rec["Acres"]) if rec.get("Acres") not in (None, "") else None
        except (TypeError, ValueError):
            acres = None
        years = sorted(a["years"], reverse=True)
        years_detail = [
            {"year": y,
             "amount_due": round(a["by_year"][y]["amount_due"], 2),
             "original_due": round(a["by_year"][y]["original_due"], 2),
             "bills": sorted(set(a["by_year"][y]["bills"])),
             "flags": sorted(a["by_year"][y]["flags"]),
             "line_items": a["by_year"][y]["line_items"]}
            for y in years if y in a["by_year"]
        ]
        payments = sorted(a["payments"], key=lambda p: p.get("date") or "")
        bits = [owner or "Unknown owner",
                f"{county} NC delinquent tax ${owed:,.0f} owed",
                f"parcel {parcel}"]
        if years:
            bits.append(f"TY{years[-1]}-{years[0]}" if len(years) > 1 else f"TY{years[0]}")
        if outside_firm:
            bits.append("referred to outside law firm")
        elif advertised:
            bits.append("tax lien advertised")

        out.append(Listing(
            source=slug,
            source_url=source_url,
            listing_type=ListingType.TAX_LIEN,
            property_kind=PropertyKind.UNKNOWN,
            state="NC",
            county=county,
            parcel_id=parcel,
            street_address=street,
            city=city,
            zip_code=zipc,
            legal_description=legal,
            owner_name=owner,
            defendant=owner,
            acreage=acres,
            market_value=market,
            judgment_amount=owed,
            foreclosure_process="tax",
            auction_status=("referred_outside_counsel" if outside_firm
                            else "advertised" if advertised else None),
            description=" \u2014 ".join(bits)[:300],
            first_seen=now,
            last_seen=now,
            raw={"avalon_wildfire": {
                "county": county,
                "parcel": parcel,
                "owner": owner,
                "amount_owed": owed,
                "tax_years": years,
                "years_detail": years_detail,
                "amount_by_year": {str(d["year"]): d["amount_due"] for d in years_detail},
                "oldest_delinquent_year": years[-1] if years else None,
                "bill_numbers": sorted(set(a["bills"]))[:10],
                "bill_count": len(a["bills"]),
                "flags": flags,
                "advertised": advertised,
                "outside_law_firm": outside_firm,
                "delinquent_flag": any(_FLAG_DELINQUENT in f for f in flags),
                "has_payment_history": bool(payments),
                "payments": payments,
                # DPA_LEAD_RULES.md section 7's "last tax payment date, amount and payer
                # name" field group, read uniformly off this same ``payments`` field (not
                # just its presence) and matching the field names rutherford_wildfire_tax.py
                # exposes for the same board-row concept.
                "last_payment_date": (payments[-1].get("date") if payments else None),
                "last_payment_amount": (payments[-1].get("amount") if payments else None),
                "last_payment_payer": (payments[-1].get("payer") if payments else None),
                "owner_mailing": _mailing(rec),
                "situs_raw": situs_raw,
                "situs_vacant_lot": vacant_lot,
                "assessed_real_value": real_value,
                "id_hash": _clean(rec.get("IDHash")),
                "dateless": True,
                "source": "sturgis_avalon_wildfire",
            }},
        ))
    return out


# --------------------------------------------------------------------------- #
# resumable state (per county -- separate files, same shape as Rutherford's)
# --------------------------------------------------------------------------- #

def _state_path(county: str) -> Path:
    return _REPO / "data" / f"avalon_{county.lower()}_wildfire_state.json"


def _bills_path(county: str) -> Path:
    return _state_path(county).with_name(f"avalon_{county.lower()}_wildfire_bills.jsonl")


def _sig(years: list[int]) -> str:
    return "S=Unpaid;T=Property;Y=" + ",".join(str(y) for y in years)


def _load_state(county: str, years: list[int]) -> dict:
    fresh = {"version": 1, "sig": _sig(years), "started_at": time.time(),
             "updated_at": time.time(), "complete": False, "years": {}}
    path = _state_path(county)
    bills_path = _bills_path(county)
    try:
        st = json.loads(path.read_text())
        age_h = (time.time() - float(st.get("updated_at", 0))) / 3600.0
        if st.get("version") == 1 and st.get("sig") == fresh["sig"] and age_h <= RESUME_MAX_AGE_H:
            return st
    except (OSError, ValueError, TypeError):
        pass
    try:
        bills_path.parent.mkdir(parents=True, exist_ok=True)
        bills_path.write_text("")
    except OSError as exc:
        log.warning("avalon_wildfire.state_reset_failed", county=county, error=str(exc)[:120])
    return fresh


def _save_state(county: str, st: dict) -> None:
    st["updated_at"] = time.time()
    try:
        tmp = _state_path(county).with_suffix(".tmp")
        tmp.write_text(json.dumps(st))
        tmp.replace(_state_path(county))
    except OSError as exc:
        log.warning("avalon_wildfire.state_save_failed", county=county, error=str(exc)[:120])


def _append_bills(county: str, recs: list[dict]) -> None:
    if not recs:
        return
    try:
        with _bills_path(county).open("a") as f:
            for r in recs:
                f.write(json.dumps(r) + "\n")
    except OSError as exc:
        log.warning("avalon_wildfire.bills_append_failed", county=county, error=str(exc)[:120])


def _load_bills(county: str) -> list[dict]:
    out: list[dict] = []
    try:
        with _bills_path(county).open() as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        continue
    except OSError:
        pass
    return out


def _facets(years: Iterable[int]) -> dict[str, dict[str, bool]]:
    return {"Status": {"Unpaid": True}, "Type": {"Property": True},
            "Years": {str(y): True for y in years}}


async def _sweep_year(c, url: str, county: str, year: int, st: dict, on_page, budget) -> bool:
    """Identical paging logic to rutherford_wildfire_tax._sweep_year, parametrized by county
    (its own state/bills files, its own log prefix)."""
    ys = st["years"].setdefault(str(year), {"total": None, "next_skip": 0, "fetched": 0, "done": False})
    if ys.get("done"):
        return True
    body = {"value": "", "skip": 0, "facets": _facets([year]), "direct": False}
    token: str | None = None
    remints = 0
    minted = False
    skip = int(ys.get("next_skip") or 0)
    seen: set[str] = set()

    while True:
        if not budget():
            return False
        body["skip"] = skip
        try:
            if token is None and skip > 0 and not minted:
                minted = True
                first = await _post_page(c, url, {**body, "skip": 0}, None)
                token = first.get("SearchToken") or None
                ys["total"] = int(first.get("TotalRecords") or ys.get("total") or 0)
                await asyncio.sleep(EXTRA_DELAY_S)
            payload = await _post_page(c, url, body, token)
        except PermissionError:
            remints += 1
            if remints > MAX_TOKEN_REMINTS:
                raise RuntimeError(f"search token rejected {remints} times for {county} TY{year}")
            token = None
            first = await _post_page(c, url, {**body, "skip": 0}, None)
            token = first.get("SearchToken") or None
            continue
        token = payload.get("SearchToken") or token
        if ys.get("total") in (None, 0):
            ys["total"] = int(payload.get("TotalRecords") or 0)
        recs = payload.get("Records") or []
        if not recs:
            ys["done"] = True
            _save_state(county, st)
            break
        keep: list[dict] = []
        for rec in recs:
            key = str(rec.get("IDHash") or rec.get("Bill") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            ys["fetched"] = int(ys.get("fetched") or 0) + 1
            if _is_real_estate(rec, county) and _clean(rec.get("ParcelNumber")):
                keep.append(rec)
        _append_bills(county, keep)
        skip += PAGE_SIZE
        ys["next_skip"] = skip
        total = int(ys.get("total") or 0)
        if total and skip >= total:
            ys["done"] = True
        _save_state(county, st)
        on_page(len(keep))
        if ys["done"]:
            break
        await asyncio.sleep(EXTRA_DELAY_S)

    fetched, total = int(ys.get("fetched") or 0), int(ys.get("total") or 0)
    if total and fetched < total * SHORTFALL_WARN:
        log.warning("avalon_wildfire.year_short", county=county, year=year, reported=total, fetched=fetched)
    log.info("avalon_wildfire.year", county=county, year=year, total=total, fetched=fetched)
    return True


# --------------------------------------------------------------------------- #
# scraper
# --------------------------------------------------------------------------- #

class _AvalonCountyWildfireTax(BaseScraper):
    """Base for one county's sweep. Concrete subclasses below set ``county``/``client_id``."""
    category = "county_tax"
    expected_min_count = 0
    requires_apify = False
    county: str = ""
    client_id: str = ""
    timeout_s = float(os.environ.get("BURKE_CLEVELAND_WILDFIRE_TIMEOUT_S", "3000"))
    max_pages_total: int | None = (
        int(os.environ["BURKE_CLEVELAND_WILDFIRE_MAX_PAGES_TOTAL"])
        if os.environ.get("BURKE_CLEVELAND_WILDFIRE_MAX_PAGES_TOTAL") else None)

    def apply_row_limit(self, n: int) -> None:
        self.max_pages_total = max(1, math.ceil(max(1, n) / 6))

    async def fetch(self) -> Iterable[Listing]:
        if not ENABLED:
            return []
        years = _delinquent_years()
        st = _load_state(self.county, years)
        url = DEFAULT_API_HOST.rstrip("/") + f"/data/{self.client_id}/Wildfire/Records"

        age_h = (time.time() - float(st.get("updated_at", 0))) / 3600.0
        if st.get("complete") and age_h <= CACHE_MAX_AGE_H:
            out = _records_to_listings(_load_bills(self.county), self.county, url, self.slug)
            log.info("avalon_wildfire.cache_hit", county=self.county, age_h=round(age_h, 1),
                     listings=len(out))
            return out

        path = f"/data/{self.client_id}/Wildfire/Records"
        if _robots_strict() and await _robots_blocks(DEFAULT_API_HOST, path):
            log.info("avalon_wildfire.robots_skip", county=self.county, host=DEFAULT_API_HOST, path=path)
            return []

        pages = {"n": 0, "real": 0}
        rolled_at = {"n": 0}

        def budget() -> bool:
            return self.max_pages_total is None or pages["n"] < self.max_pages_total

        def rollup() -> list[Listing]:
            return _records_to_listings(_load_bills(self.county), self.county, url, self.slug)

        def on_page(n_real: int) -> None:
            pages["n"] += 1
            pages["real"] += n_real
            if pages["n"] - rolled_at["n"] >= 25:
                rolled_at["n"] = pages["n"]
                self.partial = rollup()

        walled: str | None = None
        all_done = True
        try:
            async with client(timeout=90.0) as c:
                for year in years:
                    try:
                        done = await _sweep_year(c, url, self.county, year, st, on_page, budget)
                    except WildfireWall as exc:
                        walled = str(exc)
                        all_done = False
                        break
                    except (WildfireNotJson, RuntimeError, OSError) as exc:
                        log.error("avalon_wildfire.year_failed", county=self.county, year=year,
                                  error=str(exc)[:200])
                        all_done = False
                        continue
                    if not done:
                        all_done = False
                        break
        except asyncio.CancelledError:
            self.partial = rollup()
            raise

        st["complete"] = bool(all_done and not walled
                              and all(st["years"].get(str(y), {}).get("done") for y in years))
        _save_state(self.county, st)
        out = rollup()
        self.partial = out
        log.info("avalon_wildfire.done", county=self.county, pages=pages["n"], complete=st["complete"],
                 walled=walled, distinct_parcels=len(out),
                 total_owed=round(sum(li.judgment_amount or 0.0 for li in out), 2))
        if walled and not out:
            import httpx
            raise httpx.HTTPStatusError(f"wildfire wall: {walled}",
                                        request=httpx.Request("POST", url),
                                        response=httpx.Response(403))
        return out


class BurkeWildfireTax(_AvalonCountyWildfireTax):
    slug = "counties_nc.burke_wildfire_tax"
    name = "Burke NC delinquent tax bills (Sturgis Wildfire API)"
    county = "Burke"
    client_id = COUNTIES["Burke"]["client_id"]


class ClevelandWildfireTax(_AvalonCountyWildfireTax):
    slug = "counties_nc.cleveland_wildfire_tax"
    name = "Cleveland NC delinquent tax bills (Sturgis Wildfire API)"
    county = "Cleveland"
    client_id = COUNTIES["Cleveland"]["client_id"]
