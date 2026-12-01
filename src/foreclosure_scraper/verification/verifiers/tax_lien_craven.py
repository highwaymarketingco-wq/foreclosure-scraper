"""tax_lien, Craven County NC: is there a real delinquent property-tax balance on this parcel,
re-checked against the SAME live source the claim came from -- gis.cravencountync.gov's own
ArcGIS "mMaps/Property" MapServer, layer 17 (TaxTable), the identical endpoint
counties_nc/craven_tax_table.py already reads to write raw['multi_year_delinquent_tax'] /
raw['two_year_delinquent'] / raw['tax_aging_surfaced'].

WHY THIS EXISTS (2026-12-01, user-directed source-sourcing: craven_tax_table.py's own docstring
already flagged this exact gap -- "no Craven verifier exists yet to turn this module's real
raw['multi_year_delinquent_tax'] hits into [atty_tax_verified_confirmed]'s positive signal").

NOT a per-parcel lookup, the SAME bulk-then-join shape craven_tax_table.py uses, for a concrete
reason: layer 17 is 562,799 rows unfiltered (one row per parcel PER YEAR, live-checked
2026-12-01) -- far too large to cache whole per sweep run (_arcgis_layer.query_one()'s own
docstring calls out exactly this shape, citing Spartanburg's 183K-row CAMA layer and Greenwood's
39K as the examples that need a per-row targeted query instead). But there is no safe per-row
WHERE clause here: the layer's own PID field is a FIXED-WIDTH, inconsistently-spaced display
string ("7-043   -5000", "1-045-1 -006") and the board's parcel_id is that same string with
every non-alphanumeric character stripped (craven_tax_table._compact_pid) -- a one-way transform;
reconstructing the exact original spacing from the compact form to build a WHERE clause is not
reliably possible. The SAME server-side filter craven_tax_table.py already uses
(TaxRoll_TotalDue > 0 AND TaxYear <= the latest matured levy year) keeps the bulk pull to the
genuinely delinquent subset only -- 3,570 rows live-confirmed 2026-11-17 by that module's own
docstring -- small enough to load once per sweep run and join locally by compact_pid, exactly
like Pickens' own list-based verifier caches its bulk list (tax_lien_pickens._load, _RUNS).

VERDICTS, and why there is no `refuted` branch. `applies()` matches ONLY rows carrying one of
craven_tax_table.py's own claim blocks (source == ROLL_KEY) -- so by construction, every row
this verifier ever checks was ALREADY confirmed delinquent at some past `checked_at`, via this
EXACT same live query. That rules out "this claim was never true" (refuted's own meaning): the
claim was true when made, checked against the live source, not inferred. So:
  confirmed   the row's own compact_pid is STILL in the current delinquent pull (a matured,
              unpaid year, per tax_calendar.levy_year_is_delinquent) -- the delinquency is
              current, not just a past snapshot.
  stale       the pid is NOT in the current delinquent pull. The claim WAS true (the same live
              source already proved it, at the claim's own checked_at) and is not true now --
              paid since. This layer carries no payment-date/transaction history (unlike
              Buncombe's bill pages), so a finer "paid on time vs paid late" distinction is not
              answerable here; "stale" is the honest verdict for "was real, now resolved,"
              matching the registry's own definition, not "refuted" (never true).
  unconfirmed no usable parcel_id (parcel_unresolvable), the bulk layer load failed or came back
              incomplete (layer_unavailable / layer_incomplete).

Gated the same honest way as every sibling tax verifier: GOVERNS removes the scorer's tax_lien/
tax_sale signal on a stale answer (a real but resolved delinquency); confirmed removes nothing.
"""
from __future__ import annotations

import asyncio
import re
import weakref
from datetime import date
from typing import Any, Optional
from urllib.parse import urlencode

from ...tax_calendar import levy_year_is_delinquent
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30           # a balance changes when paid; re-check monthly
RETRY_DAYS = 7          # an unreadable layer is retried after a week
SOURCE = "gis.cravencountync.gov"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
ROW_SUMMARY_EXCLUDE = ("owner_name",)

STATE, COUNTY = "NC", "Craven"
ROLL_KEY = "counties_nc.craven_tax_table"      # craven_tax_table.SLUG -- the producer this verifies
HOST = "https://gis.cravencountync.gov"
LAYER = f"{HOST}/arcgis/rest/services/mMaps/Property/MapServer/17"
OUT_FIELDS = "PID,TaxYear,TaxRoll_TotalDue"
PAGE_SIZE = 2000
MAX_PAGES = 20          # same defensive ceiling as craven_tax_table.py's own CRAVEN_TAX_MAX_PAGES

_NAME = __name__.rsplit(".", 1)[-1]

_NON_ALNUM = re.compile(r"[^0-9A-Za-z]")


def _compact_pid(pid: Any) -> str:
    """Identical transform to craven_tax_table._compact_pid -- duplicated on purpose (a verifier
    imports from its scraper for pure logic has no precedent in this codebase, and the two sides
    must independently reach the same join key, not share a moving target)."""
    return _NON_ALNUM.sub("", str(pid or "")).upper()


def _raw(row: Any) -> dict:
    return tc.raw_of(row)


def _own_claim(row: Any) -> bool:
    """True only for a row carrying one of craven_tax_table.py's OWN blocks (source == ROLL_KEY)
    -- never a row flagged by some other, unrelated Craven producer this verifier cannot speak
    for."""
    raw = _raw(row)
    for key in ("multi_year_delinquent_tax", "two_year_delinquent", "tax_aging_surfaced"):
        blk = raw.get(key)
        if isinstance(blk, dict) and blk.get("source") == ROLL_KEY:
            return True
    return False


def applies(row: Any) -> bool:
    return (str(tc.g(row, "state") or "").strip().upper() == STATE
            and str(tc.g(row, "county") or "").strip().lower() == COUNTY.lower()
            and _own_claim(row))


def parcel_id_of(row: Any) -> Optional[str]:
    pid = tc.g(row, "parcel_id")
    compact = _compact_pid(pid)
    return compact or None


def _matured_cutoff_year(today: Optional[date] = None) -> int:
    """The latest levy year whose delinquency date has already passed -- identical rule to
    craven_tax_table._matured_cutoff_year, reimplemented here for the same reason as
    _compact_pid above."""
    today = today or date.today()
    cutoff = today.year - 1
    while not levy_year_is_delinquent(cutoff, STATE, COUNTY, today=today):
        cutoff -= 1
    return cutoff


def _query_url(where: str, offset: int) -> str:
    params = {"where": where, "outFields": OUT_FIELDS, "returnGeometry": "false",
              "resultRecordCount": str(PAGE_SIZE), "resultOffset": str(offset), "f": "json"}
    return f"{LAYER}/query?{urlencode(params)}"


class _Delinquent:
    __slots__ = ("by_pid", "error")

    def __init__(self) -> None:
        self.by_pid: dict[str, dict] = {}
        self.error: Optional[str] = None


async def _load(client: Any, cutoff: int) -> _Delinquent:
    """The current delinquent subset (TaxRoll_TotalDue > 0 AND TaxYear <= cutoff), paginated,
    grouped by compact_pid -- the same filter and join key craven_tax_table.fetch_delinquent_by_pid
    uses, rebuilt here against the sweep's own Fetcher (get_json) rather than a raw httpx client
    (so the Fetcher's per-host pacing and capture apply, like every other verifier)."""
    out = _Delinquent()
    where = f"TaxRoll_TotalDue > 0 AND TaxYear <= {cutoff}"
    offset = 0
    try:
        for _ in range(MAX_PAGES):
            data = await client.get_json(_query_url(where, offset))
            if isinstance(data, dict) and data.get("error"):
                raise RuntimeError(f"ArcGIS error: {str(data['error'])[:200]}")
            feats = (data or {}).get("features") or []
            for f in feats:
                a = f.get("attributes") or {}
                pid = _compact_pid(a.get("PID"))
                year, due = a.get("TaxYear"), a.get("TaxRoll_TotalDue")
                if not pid or year is None or not isinstance(due, (int, float)) or due <= 0:
                    continue
                if not levy_year_is_delinquent(int(year), STATE, COUNTY):
                    continue
                rec = out.by_pid.setdefault(pid, {"years": set(), "total_due": 0.0})
                rec["years"].add(int(year))
                rec["total_due"] = round(rec["total_due"] + float(due), 2)
            offset += len(feats)
            if not feats or not data.get("exceededTransferLimit"):
                break
    except Exception as exc:  # noqa: BLE001 - the verifier answers unconfirmed on this
        out.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        return out
    for rec in out.by_pid.values():
        rec["years"] = sorted(rec["years"])
    return out


#: client -> _Delinquent | asyncio.Task: one load per sweep run (the sweep makes one client per
#: run), shared by every Craven row this run checks -- same shape as tax_lien_pickens.lists_for.
_RUNS: "weakref.WeakKeyDictionary[Any, Any]" = weakref.WeakKeyDictionary()


async def _delinquent_for(client: Any, cutoff: int) -> _Delinquent:
    """The sweep's own per-run cache (one load shared by every Craven row this run checks), same
    shape as tax_lien_pickens.lists_for / _arcgis_layer.layer_for."""
    try:
        per = _RUNS.get(client)
    except TypeError:
        per = None
    if isinstance(per, _Delinquent):
        return per
    loop = asyncio.get_running_loop()
    if not (isinstance(per, asyncio.Task) and per.get_loop() is loop):
        per = loop.create_task(_load(client, cutoff))
        try:
            _RUNS[client] = per
        except TypeError:
            pass

        def _done(t: "asyncio.Task", client=client) -> None:
            if not t.cancelled() and t.exception() is None:
                try:
                    _RUNS[client] = t.result()
                except TypeError:
                    pass
        per.add_done_callback(_done)
    return await asyncio.shield(per)


def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: Any, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    pid = parcel_id_of(row)
    if not pid:
        return _res("unconfirmed", {"reason": "parcel_unresolvable",
                                    "parcel_id": tc.g(row, "parcel_id")})
    cutoff = _matured_cutoff_year(today)
    delinquent = await _delinquent_for(client, cutoff)
    if delinquent.error:
        return _res("unconfirmed", {"reason": "layer_unavailable", "layer_error": delinquent.error,
                                    "pid": pid})
    hit = delinquent.by_pid.get(pid)
    ev: dict[str, Any] = {"pid": pid, "layer": LAYER, "matured_cutoff_year": cutoff,
                          "delinquent_pids_in_pool": len(delinquent.by_pid)}
    if hit is not None:
        ev.update(years=hit["years"], years_delinquent=len(hit["years"]), total_due=hit["total_due"],
                  under_500=hit["total_due"] < 500.0, balance_under_25=hit["total_due"] < tc.DE_MINIMIS)
        return _res("confirmed", ev)
    ev["reason"] = "not_in_current_delinquent_pool"
    return _res("stale", ev)
