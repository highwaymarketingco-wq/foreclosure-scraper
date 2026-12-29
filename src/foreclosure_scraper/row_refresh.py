"""Refresh rows already on the board from a newer scrape of the same source (item R5).

The pull's apply only appends, so a new sale date, amount or status on a row already on the
board never landed. This module decides, row by row, what a newer observation may change.

MATCH: the candidate's dedupe_key(), then identity (same source, state, county, listing
family, and no disagreement on parcel, house number, case number, owner or source id).
Two rows that pass, or none, means nothing changes.

NEWER-WINS: the candidate's last_seen (when the source was read) must be later than the
row's. A blank never replaces a value. A value under an unexpired decisive verification is
left alone. A terminal status is not reopened. A sale date is not moved back to a date that
had already passed when it was read. A tax balance is taken only for a late bill of the same
or a later year.

An asking price is never a bid (docs/DPA_LEAD_RULES.md): opening_bid is not written on a
listed_for_sale, bank_owned or asking-price-source row. A status that comes from a civil
judgment is written only together with the raw nc_ecourts status that says it.

last_seen marks the whole row as current, so it moves only when nothing was held and the
newest read re-reported every sale, status and bid value the row carries. Changes that pass
are still written; the note block's time then keeps an older read from undoing them.

Nothing here reads or writes a file or a database; scripts/refresh_existing_rows.py does.
"""
from __future__ import annotations

import copy
import re
from datetime import date, datetime, timedelta, timezone

from . import tax_calendar
from .dedupe import (_house_no_of, _owner_key, identity, identity_conflict, PARCEL,
                     source_feature_sig)
from .enrichment_tax_owed import _SOURCES, _years_fields, enrich_tax_owed, tax_year_status
from .models import TERMINAL_AUCTION_STATUSES, Listing, _normalize_case, _normalize_parcel
from .valuation.calc import RETAIL_PRICE_SOURCES
from .verification.core import DECISIVE, is_expired, parse_ts, records_of

SALE_DATE_FIELDS = ("sale_date", "upset_bid_deadline", "redemption_deadline")
MONEY_FIELDS = ("opening_bid", "judgment_amount")
TEXT_FIELDS = ("sale_time", "sale_location", "auction_status")
FIELDS = SALE_DATE_FIELDS + MONEY_FIELDS + TEXT_FIELDS

# Sources whose price is what a seller or a listing portal asks, on top of the valuation's own set.
ASKING_PRICE_SOURCES = RETAIL_PRICE_SOURCES | {
    "national.zillow_foreclosures", "national.trulia", "national.trulia_foreclosures",
    "national.xome", "national.craigslist_fsbo", "national.landsofamerica", "national.loopnet",
    "national.crexi_multifamily", "national.foreclosure_dot_com", "national.propwire_foreclosures",
}
ASKING_CATEGORIES = {"listed_for_sale", "bank_owned"}

# Never a top-level key of the note block: enrichment_tax_owed reads the top-level keys of a
# raw block, so an amount or year key there would be read back as the row's own tax.
NOTE = "pull_refresh"

_TAX_TYPES = {"tax_lien", "tax_bill_not_due", "tax_one_year_late", "unknown"}
_TAX_SIGNALS = {"tax_lien", "tax_sale_overage"}
_SALE_SIGNALS = {"foreclosure_sale_list", "foreclosure_rod", "nc_ecourts_case",
                 "sc_public_index_charleston"}
_YEAR_LEAVES = ("year", "tax_year", "bill_year", "levy_year")
# ids a source gives one record. Two different values are two records (a second lien, a new
# listing) even when parcel, address and owner all agree.
_RECORD_IDS = ("lien_id", "listing_id", "zpid", "id_hash", "notice_id", "account_number",
               "our_file", "court_file")


def blank(v, money: bool = False) -> bool:
    if v is None or v == "" or v == [] or v == {}:
        return True
    return money and isinstance(v, (int, float)) and v == 0


def _v(x) -> str:
    return str(getattr(x, "value", x) or "")


def _cty(v) -> str:
    return re.sub(r"county$", "", re.sub(r"[^a-z0-9]", "", str(v or "").lower()))


# ---------------------------------------------------------------------------------- candidates

def load_candidates(dicts, now: datetime | None = None) -> tuple[list[dict], dict]:
    """[{key, obs, li, rec, tax}] from scraped Listing dicts, and why any were left out.

    A dict with no last_seen is left out: Listing would default it to the current time and an
    old scrape would then beat everything on the board."""
    now = now or datetime.now(timezone.utc)
    skipped: dict[str, int] = {}
    out: list[dict] = []

    def skip(why):
        skipped[why] = skipped.get(why, 0) + 1

    for d in dicts:
        obs = parse_ts(d.get("last_seen")) if isinstance(d, dict) else None
        if obs is None:
            skip("no_observation_date")
            continue
        if obs > now + timedelta(days=1):
            skip("observation_date_in_future")
            continue
        try:
            li = Listing.model_validate(d)
            key = li.dedupe_key()
        except Exception:  # noqa: BLE001
            skip("invalid_row")
            continue
        out.append({"key": key, "obs": obs, "li": li, "rec": li.model_dump(mode="json"),
                    "tax": None})
    # the tax figure an append of the same row would have carried (own record only)
    copies = [c["li"].model_copy(deep=True) for c in out]
    if copies:
        enrich_tax_owed(copies)
    for c, li in zip(out, copies):
        owed = li.raw.get("tax_owed") if isinstance(li.raw, dict) else None
        if isinstance(owed, dict) and owed.get("basis", "own_record") == "own_record":
            c["tax"] = owed
    return out, skipped


# ------------------------------------------------------------------------------------ identity

def identity_reason(cand: dict, row: dict, key: str) -> str | None:
    """Why this board row is not the candidate's record, or None."""
    c = cand["rec"]
    if str(c.get("source") or "") != str(row.get("source") or ""):
        return "other_source"
    if (c.get("state") or "") != (row.get("state") or ""):
        return "state"
    if _cty(c.get("county")) != _cty(row.get("county")):
        return "county"
    a, b = _v(c.get("listing_type")), _v(row.get("listing_type"))
    if a != b and not (a in _TAX_TYPES and b in _TAX_TYPES):
        return "listing_type"
    pa, pb = _normalize_parcel(c.get("parcel_id")), _normalize_parcel(row.get("parcel_id"))
    if pa and pb and pa != pb:
        return "parcel"
    ha, hb = _house_no_of(c.get("street_address")), _house_no_of(row.get("street_address"))
    if ha and hb and ha != hb:
        return "house_number"
    na, nb = _normalize_case(c.get("case_number")), _normalize_case(row.get("case_number"))
    if na and nb and na != nb:
        return "case_number"
    oa, ob = _owner_key(c.get("owner_name")), _owner_key(row.get("owner_name"))
    if oa and ob and oa != ob:
        return "owner"
    cr, rr = c.get("raw") or {}, row.get("raw") or {}
    for name in _source_blocks(str(c.get("source") or ""), cr):
        ob = rr.get(name)
        for k in _RECORD_IDS:
            x, y = cr[name].get(k), ob.get(k) if isinstance(ob, dict) else None
            if not blank(x) and not blank(y) and str(x) != str(y):
                return "record_id"
    fa = source_feature_sig(c.get("source"), c.get("raw"))
    fb = source_feature_sig(row.get("source"), row.get("raw"))
    if fa and fb and fa != fb:
        return "source_id"
    if identity_conflict(identity(c), identity(row), PARCEL) == "parcel":
        return "source_parcel"
    # a key that is only a page address or a case number needs something that names the record
    if key.startswith(("url:", "case:")):
        named = (na and nb) or (oa and ob) or (pa and pb) or (fa and fb)
        dc, dr = _owner_key(c.get("defendant")), _owner_key(row.get("defendant"))
        if not (named or (dc and dc == dr)):
            return "nothing_names_record"
    return None


# ------------------------------------------------------------------------------------ verified

def verified_hold(raw: dict, now: datetime) -> tuple[bool, bool]:
    """(tax facts are verified, sale facts are verified) by an unexpired decisive record."""
    tax = sale = False
    for r in records_of(raw):
        if r.get("verdict") not in DECISIVE or is_expired(r, now):
            continue
        sig = str(r.get("signal") or "")
        gov = " ".join(str(g) for g in (r.get("governs") or []))
        if sig in _TAX_SIGNALS or "tax" in gov:
            tax = True
        if sig in _SALE_SIGNALS or "foreclosure" in gov or "sale" in gov.replace("tax_sale", ""):
            sale = True
    chk = raw.get("tax_county_check")
    if isinstance(chk, dict) and chk.get("verdict") in DECISIVE:
        tax = True
    return tax, sale


# ------------------------------------------------------------------------------------ planning

def price_is_asking(row: dict) -> bool:
    """A listed_for_sale, bank_owned or asking-price-source record: its price is not a bid."""
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    return (str(row.get("source") or "") in ASKING_PRICE_SOURCES
            or raw.get("board_category") in ASKING_CATEGORIES
            or _v(row.get("listing_type")) == "reo")


def _confirmed_live(raw: dict, now: datetime) -> bool:
    return any(r.get("signal") == "nc_ecourts_case" and r.get("verdict") == "confirmed"
               and not is_expired(r, now) for r in records_of(raw))


def _judgment_support(source: str, status, reads: list[dict], row_raw: dict
                      ) -> tuple[str | None, dict]:
    """(why a civil-judgment status may not be filled, the block leaves that support it)."""
    from .scrapers.counties_nc.nc_ecourts_lis_pendens import _closed_judgment_status
    blocks = [(c["rec"].get("raw") or {}).get("nc_ecourts") for c in reads]
    if "nc_ecourts" not in source and not any(isinstance(b, dict) for b in blocks):
        return None, {}
    want = str(status).strip().lower()
    for b in reversed(blocks):
        said = str(b.get("civilJudgmentStatus") or "") if isinstance(b, dict) else ""
        if _closed_judgment_status(said.strip().lower()) != want:
            continue
        old = row_raw.get("nc_ecourts") if isinstance(row_raw.get("nc_ecourts"), dict) else {}
        for k in ("judgmentId", "caseID"):
            if not blank(old.get(k)) and not blank(b.get(k)) and str(old[k]) != str(b[k]):
                return "other_judgment", {}
        leaves = {k: v for k, v in b.items() if not blank(v) and (k not in old or blank(old[k]))}
        leaves["civilJudgmentStatus"] = said
        return None, {k: v for k, v in leaves.items() if old.get(k) != v}
    return "status_without_block", {}

def _same(field: str, a, b) -> bool:
    if field in SALE_DATE_FIELDS:
        x, y = parse_ts(a), parse_ts(b)
        if x and y:
            return x == y
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() == b.strip().lower()
    return a == b


def _newest(values: list[tuple[datetime, object]], field: str):
    """(value, obs) of the newest non-blank; ('conflict') when two reads of the newest day
    disagree (two records of one batch mapped to one row)."""
    vals = [(o, v) for o, v in values if not blank(v, field in MONEY_FIELDS)]
    if not vals:
        return None
    vals.sort(key=lambda t: t[0])
    obs, val = vals[-1]
    if any(o.date() == obs.date() and not _same(field, v, val) for o, v in vals):
        return "conflict"
    return val, obs


def _source_blocks(source: str, raw: dict) -> list[str]:
    """The raw blocks that are this source's own record of the row."""
    names = [source.split(".")[-1], "upset_bid"]
    if ".arcgis_distress." in source:
        names.append("arcgis_distress")
    names += [key for sub, (key, _f, _k) in _SOURCES.items() if sub in source]
    return sorted({n for n in names if isinstance(raw.get(n), dict)})


def _year(block: dict) -> int | None:
    for k in _YEAR_LEAVES:
        y = tax_calendar.levy_year(block.get(k))
        if y is not None:
            return y
    return None


def _year_hold(old_year, new_year, row: dict, today: date) -> str | None:
    if new_year is None:
        return "blank_year" if old_year is not None else None
    if old_year is not None and new_year < old_year:
        return "older_year"
    if not tax_calendar.levy_year_is_delinquent(new_year, row.get("state"), row.get("county"), today):
        return "bill_not_late"
    return None


def _yearless_hold(tax: dict, year: int | None, old_owed: dict | None) -> str | None:
    """A delinquent-tax total with no single bill year: not when it includes a bill that is not
    late yet, and a row with no figure gets one only when a late year is listed."""
    if year is not None or tax.get("kind", "delinquent_tax") != "delinquent_tax":
        return None
    if tax.get("not_yet_late_years"):
        return "bill_not_late"
    if old_owed is None and not tax.get("years_delinquent"):
        return "blank_year"
    return None


def plan_row(row: dict, cands: list[dict], now: datetime) -> tuple[dict | None, list, dict]:
    """(new record, changed names, held {reason: n}) for one matched board row; the new record
    is None when nothing may change. Anything in `held` keeps last_seen. `row` is not modified."""
    held: dict[str, int] = {}

    def hold(why):
        held[why] = held.get(why, 0) + 1

    row_seen = parse_ts(row.get("last_seen"))
    note = (row.get("raw") or {}).get(NOTE)
    noted = parse_ts(note.get("at")) if isinstance(note, dict) else None
    if noted and (row_seen is None or noted > row_seen):
        row_seen = noted        # an earlier refresh already took values from a read this new
    newer = [c for c in cands if row_seen is None or c["obs"] > row_seen]
    if not newer:
        hold("row_as_new_or_newer")
        return None, [], held
    newer.sort(key=lambda c: c["obs"])
    today = now.date()
    new = copy.deepcopy(row)
    raw = new.get("raw") if isinstance(new.get("raw"), dict) else {}
    new["raw"] = raw
    tax_ok, sale_ok = verified_hold(raw, now)
    changed: list[str] = []
    previous: dict = {}
    latest = newer[-1]
    last_day = [c for c in newer if c["obs"].date() == latest["obs"].date()]
    asking = price_is_asking(row) or any(price_is_asking(c["rec"]) for c in newer)

    # a populated sale, status or bid value the newest read says nothing about
    silent = any(not blank(row.get(f), f in MONEY_FIELDS)
                 and all(blank(c["rec"].get(f), f in MONEY_FIELDS) for c in last_day)
                 for f in FIELDS)
    if raw.get("upset_bid") and not any((c["rec"].get("raw") or {}).get("upset_bid")
                                        for c in last_day):
        silent = True

    for f in FIELDS:
        got = _newest([(c["obs"], c["rec"].get(f)) for c in newer], f)
        if got is None:
            continue
        if got == "conflict":
            hold("conflict_in_batch")
            continue
        val, obs = got
        old = row.get(f)
        money = f in MONEY_FIELDS
        if not blank(old, money) and _same(f, old, val):
            continue
        if f == "opening_bid" and asking:
            # an asking price already kept as the row's list_price is nothing new
            if not (blank(old, True) and raw.get("list_price") == val):
                hold("asking_price_not_a_bid")
            continue
        if not blank(old, money):
            if sale_ok:
                hold("verified_sale")
                continue
        if f == "auction_status":
            if (str(old or "").lower() in TERMINAL_AUCTION_STATUSES
                    and str(val).lower() not in TERMINAL_AUCTION_STATUSES):
                hold("terminal_status")
                continue
        if f in SALE_DATE_FIELDS and not blank(old):
            a, b = parse_ts(old), parse_ts(val)
            if a and b and b < a and b.date() < obs.date():
                hold("older_date")
                continue
        if f == "auction_status":
            why, leaves = _judgment_support(str(row.get("source") or ""), val, newer, raw)
            ob = raw.get("nc_ecourts") if isinstance(raw.get("nc_ecourts"), dict) else {}
            # a "stale" verdict already says the judgment ended; only a "confirmed" one disagrees
            if not why and leaves and _confirmed_live(raw, now):
                why = "verified_sale"
            if why:
                hold(why)
                continue
            if leaves:
                previous["raw:nc_ecourts"] = {k: ob.get(k) for k in leaves}
                raw["nc_ecourts"] = {**ob, **copy.deepcopy(leaves)}
                changed.append("raw:nc_ecourts")
        new[f] = val
        previous[f] = old
        changed.append(f)

    # the source's own raw record, leaf by leaf
    src = str(row.get("source") or "")
    cand_raw = latest["rec"].get("raw") or {}
    for name in _source_blocks(src, cand_raw):
        cb = cand_raw[name]
        if any((c["rec"].get("raw") or {}).get(name, cb) != cb for c in last_day):
            hold("conflict_in_batch")
            continue
        ob = raw.get(name) if isinstance(raw.get(name), dict) else {}
        diff = {k: v for k, v in cb.items() if not blank(v) and ob.get(k) != v}
        if not diff:
            continue
        is_tax = name != "upset_bid" and (latest["tax"] is not None or _year(cb) is not None
                                          or _year(ob) is not None)
        if (is_tax and tax_ok) or (name == "upset_bid" and sale_ok):
            hold("verified_tax" if is_tax else "verified_sale")
            continue
        if is_tax and _year(ob) is not None:
            why = _year_hold(_year(ob), _year(cb), row, today)
            if why:
                hold(why)
                continue
        previous[f"raw:{name}"] = {k: ob.get(k) for k in diff}
        raw[name] = {**ob, **copy.deepcopy(diff)}
        changed.append(f"raw:{name}")

    # tax owed: balance and year together
    tax = next((c["tax"] for c in reversed(newer) if c["tax"]), None)
    if len({(c["tax"].get("balance"), c["tax"].get("year")) for c in last_day if c["tax"]}) > 1:
        hold("conflict_in_batch")
        tax = None
    if tax and not blank(tax.get("balance"), True):
        old_owed = raw.get("tax_owed") if isinstance(raw.get("tax_owed"), dict) else None
        cur = old_owed or {}
        oy, ny = tax_calendar.levy_year(cur.get("year")), tax_calendar.levy_year(tax.get("year"))
        if old_owed and cur.get("balance") == tax["balance"] and (ny is None or ny == oy):
            pass
        elif old_owed and (cur.get("basis") != "own_record"
                           or str(cur.get("source") or "") != src):
            hold("tax_owed_from_elsewhere")
        elif tax_ok:
            hold("verified_tax")
        elif why := _year_hold(oy, ny, row, today):
            hold(why)
        elif why := _yearless_hold(tax, ny, old_owed):
            hold(why)
        else:
            owed = {**cur, **{k: v for k, v in tax.items() if not blank(v)}}
            owed.update({"source": src, "basis": "own_record"})
            status = tax_year_status({**raw, "tax_owed": owed}, row.get("state"),
                                     row.get("county"), today)
            owed.update({k: v for k, v in _years_fields(status).items() if not blank(v)})
            previous["tax_owed"] = old_owed
            raw["tax_owed"] = owed
            changed.append("raw:tax_owed")

    # seen again: the row is as fresh as this read, unless part of it was not confirmed
    seen = latest["obs"].strftime("%Y-%m-%dT%H:%M:%S.%f")
    if silent:
        hold("not_re_reported")
    if not held:
        new["last_seen"] = seen
    elif not changed:
        return None, [], held
    if changed:
        note = raw.get(NOTE) if isinstance(raw.get(NOTE), dict) else {}
        raw[NOTE] = {"at": seen, "source": src, "changed": changed,
                     "previous": {**(note.get("previous") or {}), **previous}}
    elif row.get("raw") is None:
        new["raw"] = row.get("raw")
    return new, changed, held


def match_rows(key: str, cands: list[dict], rows: list[tuple[int, dict]]
               ) -> tuple[dict[int, list[dict]], dict[str, int]]:
    """{row id: its candidates} for one key, and why the other candidates matched nothing."""
    out: dict[int, list[dict]] = {}
    why: dict[str, int] = {}
    for c in cands:
        reasons = [(lid, identity_reason(c, rec, key)) for lid, rec in rows]
        ok = [lid for lid, r in reasons if r is None]
        if len(ok) == 1:
            out.setdefault(ok[0], []).append(c)
            continue
        if not rows:
            r = "key_not_on_board"
        elif ok:
            r = "ambiguous"
        else:
            r = next((r for _i, r in reasons if r != "other_source"), "other_source")
        why[r] = why.get(r, 0) + 1
    return out, why
