"""elderly_disabled, SC homestead counties (York, Lexington, Spartanburg): does the county's own
CAMA/parcel GIS layer still carry the SC Code 12-37-250 homestead exemption flag (owner age 65+,
totally and permanently disabled, or legally blind -- the first $50,000 of a legal residence's
fair market value excluded) on this parcel?

WHY A SEPARATE MODULE, SAME SIGNAL. verifiers/elderly_disabled.py's own applies() covers Buncombe
NC only ("applies() covers Buncombe NC rows only: the county publishes the exemption code per
parcel and the tax bills per levy year"). scrapers/counties_sc/{york,lexington,spartanburg}_
homestead.py each write the identical claim shape that module's carries_claim() recognizes
(listing_type == elderly_disabled, raw['tax_relief'] = {"kind": "homestead_exemption", "basis":
"sc_homestead_age65_disabled", ...}, raw['gis_exempt'] = {..., "tag": "sc_homestead_exemption"})
for three SC counties the Buncombe module's state/county gate rejects outright -- documented as a
known, deliberate gap in each scraper's own docstring ("even though that verifier's applies() is
Buncombe-only and will not try to verify these rows"). gap_matrix.py's `layer == "verify"` cells
for SC/York, SC/Spartanburg, SC/Lexington under lt_elderly_disabled read exactly the shape its own
big comment at the top of that loop describes for heir_roll.py/HEIR_SOURCE: real hit rows exist
(York 78,965; Spartanburg 29,420; Lexington 28,099, live gap_matrix run 2026-11-19), built=ran, but
no registered verifier's applies() recognized them (v_applies stayed 0 for all three), so the cell
read "built-not-verified (source status unknown)" rather than ever running a check.
verification/registry.py's own contract anticipates exactly this ("Several modules may share a
SIGNAL (one per county/vendor: tax_lien_buncombe, tax_lien_ptscloud...); their applies() must not
overlap") -- this module's applies() (SC + county in COUNTIES) and the Buncombe module's (NC +
Buncombe) are disjoint by construction.

THE CLAIM is the SAME one elderly_disabled.py's Buncombe module checks: "the row's owner has the
exclusion", here read directly off a single boolean-shaped CAMA field rather than Buncombe's
Exempt code + levy-bill history, because none of these three counties' layers expose a comparable
per-year billing trail the way Buncombe's tax site does (each scraper's own docstring already
live-verified the field and its live count; see the modules named below). That makes this
verifier's check simpler by construction: one layer query, one flag, one owner comparison -- no
bill look-back is needed or attempted.

ENDPOINTS (free, anonymous, no auth/CAPTCHA/paywall -- the SAME ones each scraper already queries
to source these rows; see each module's own docstring for the live-verified counts and dates):
  York:        services1.arcgis.com/.../Parcels/FeatureServer/0/query, HOMESTEAD='Y'
               (counties_sc.york_homestead, live-verified 2026-11-11, ~80,611 parcels)
  Lexington:   maps.lex-co.com/.../Property/MapServer/4/query, Homestead='YES'
               (counties_sc.lexington_homestead, live-verified 2026-11-11, ~28,277 parcels)
  Spartanburg: maps.spartanburgcounty.org/.../CAMA_Parcels/FeatureServer/0/query,
               HomesteadNumber='H' (counties_sc.spartanburg_homestead, live-verified 2026-11-16,
               ~31,265 parcels)

WHICH PARCEL. Each scraper writes the SAME county id field it queried by as `parcel_id` (York:
ParcelID, falling back to TAXMAPID when ParcelID is blank; Lexington: TMS / TMS_No_Dash;
Spartanburg: GISParcelNumber / MAPNUMBER -- see each scraper's own two-tier fallback). This
verifier re-queries by the primary id field first, then the fallback field when the primary finds
nothing, the identical order each scraper already uses, so a row sourced on the fallback id is
still found.

VERDICTS:
  confirmed    the layer shows the homestead flag on this parcel today, and the county's owner
               string is the row's owner (or a partial/shared-surname match -- an heir, a spouse;
               the same tolerance elderly_disabled.py's Buncombe module gives a non-strict board
               parcel, since the board's own owner can be a later GIS refresh).
  unconfirmed  the flag is present but the county's owner is clearly a DIFFERENT person
               (`owner_differs_relief_present`: the property fact holds, not for this row's
               owner -- never suppresses, mirrors Buncombe's own `owner_differs` category);
               the parcel could not be found on the layer at all (`parcel_not_in_county_layer`:
               nothing proves the claim never held, only that today's id lookup found nothing --
               a retired/renumbered parcel, same caution as Buncombe's own unconfirmed-not-refuted
               choice for an unreadable parcel); the layer could not be read
               (`layer_unreadable`); or the row names no parcel id (`parcel_unresolvable`).
               the flag is absent but the county's owner is a different or only partly matching
               person (`owner_differs_flag_absent`: the parcel found is not shown to be this
               row's, so its missing flag never suppresses);
  stale        the parcel WAS found, its owner is the row's owner (or the layer names none), and
               the flag is absent today. The claim always comes from a
               producer that read this EXACT field (the bulk scraper itself, or
               enrichment_tax_relief.py's per-lead check of the same county field -- see each
               scraper's own docstring: "no further scoring change needed" because both write the
               identical raw['tax_relief'] shape), so the flag was true when the row was built and
               a parcel found with it absent today is a real change (the exemption was removed, or
               re-applied for under a different parcel after a sale), not a parcel this check
               cannot speak to. `refuted` is deliberately never returned here: unlike Buncombe's
               multi-year bill trail, a single flag check has no way to rule out the flag ever
               having been set on an EARLIER county refresh (no history is queried), so "never on
               record" is not a call this verifier can make -- an absent flag is read as `stale`
               (was true, is not now), consistent with VERDICTS' own "an aged record is handled by
               expires_at, never by rewriting its verdict" -- a false claim would correctly surface
               as `stale` repeatedly, the same scoring effect `refuted` would have (SUPPRESSING).

NOT DONE HERE (deliberately, time-boxed; a later pass's job, not a reason to withhold this one):
voter-status corroborating evidence (Buncombe's own voter check is NC-specific, vt.ncsbe.gov; SC
publishes no comparable open voter-file lookup this pipeline reads today) and an address-parcel /
lien-bill-parcel cross-check (Buncombe's v4 three-parcel judging) -- these three scrapers are
property-keyed bulk sweeps (one parcel = one row, no merge-by-address path feeding them the way
Buncombe's older address-key merge did), so the board parcel IS the row's own source parcel in
the overwhelming case; a future pass can add the same cross-check if live evidence of a mismatch
turns up.

PRIVACY (the ledger is a committed file in a public repo). Evidence keeps the verdict basis, the
county, the parcel id, the flag field name and today's value, and an owner-match CATEGORY (never
the county's owner name). ROW_SUMMARY_EXCLUDE keeps the board's owner_name out of the ledger's row
summaries too.

TTL 60 days (an exemption changes on a death, a sale, or lapses without re-application -- the same
cadence elderly_disabled.py's Buncombe module uses), retry 7.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional
from urllib.parse import urlencode

from ..core import VerificationResult, result
from .tax_lien_buncombe import owner_match

SIGNAL = "elderly_disabled"
VERSION = "v2"      # v2 (2026-12-24): an absent flag on a parcel that is not this owner's says nothing
TTL_DAYS = 60
RETRY_DAYS = 7
SOURCE = "county CAMA/parcel GIS: York/Lexington/Spartanburg SC"
GOVERNS = ("elderly_disabled", "senior_exemption")
ROW_SUMMARY_EXCLUDE = ("owner_name",)

_NAME = __name__.rsplit(".", 1)[-1]


@dataclass(frozen=True)
class _County:
    layer_url: str
    id_fields: tuple[str, ...]   # primary first, then fallback(s) -- the scraper's own order
    owner_fields: tuple[str, ...]
    out_fields: str
    flag_field: str
    flag_present: str           # the field's value meaning "homesteaded" (exact string match)


#: counties_sc.{york,lexington,spartanburg}_homestead.py's own QUERY_URL / field names (not
#: imported -- the registry does not pull the scraper stack in; a test pins these equal).
COUNTIES: dict[str, _County] = {
    "york": _County(
        layer_url="https://services1.arcgis.com/2AGLxyiJoNiVHKwq/arcgis/rest/services/Parcels/FeatureServer/0/query",
        id_fields=("ParcelID", "TAXMAPID"),
        owner_fields=("Owner1", "Owner2", "Owner3"),
        out_fields="ParcelID,TAXMAPID,Owner1,Owner2,Owner3,HOMESTEAD",
        flag_field="HOMESTEAD", flag_present="Y",
    ),
    "lexington": _County(
        layer_url="https://maps.lex-co.com/agstserver/rest/services/Property/MapServer/4/query",
        id_fields=("TMS", "TMS_No_Dash"),
        owner_fields=("Owner",),
        out_fields="TMS,TMS_No_Dash,Owner,Homestead",
        flag_field="Homestead", flag_present="YES",
    ),
    "spartanburg": _County(
        layer_url="https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0/query",
        id_fields=("GISParcelNumber", "MAPNUMBER"),
        owner_fields=("OwnerName", "TaxpayerName"),
        out_fields="GISParcelNumber,MAPNUMBER,OwnerName,TaxpayerName,HomesteadNumber",
        flag_field="HomesteadNumber", flag_present="H",
    ),
}


# ---------------------------------------------------------------------------
# which rows
# ---------------------------------------------------------------------------

def _raw(row: dict) -> dict:
    r = row.get("raw")
    return r if isinstance(r, dict) else {}


def carries_claim(row: dict) -> bool:
    if row.get("listing_type") == "elderly_disabled":
        return True
    raw = _raw(row)
    tr = raw.get("tax_relief")
    if isinstance(tr, dict) and tr.get("basis") == "sc_homestead_age65_disabled":
        return True
    ge = raw.get("gis_exempt")
    return isinstance(ge, dict) and ge.get("tag") == "sc_homestead_exemption"


def applies(row: dict) -> bool:
    if str(row.get("state") or "").strip().upper() != "SC":
        return False
    return str(row.get("county") or "").strip().lower() in COUNTIES and carries_claim(row)


# ---------------------------------------------------------------------------
# parsing (pure)
# ---------------------------------------------------------------------------

def layer_url(cfg: _County, field: str, value: str) -> str:
    return cfg.layer_url + "?" + urlencode({"where": f"{field}='{value}'",
                                            "outFields": cfg.out_fields,
                                            "returnGeometry": "false", "f": "json"})


def parse_features(data: Any, cfg: _County) -> list[dict]:
    """Every parcel the layer's JSON holds (empty when none): {'owner', 'present'}. Raises
    ValueError for an error payload or a response that is not a layer query result."""
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    if data.get("error"):
        raise ValueError(f"layer error: {str(data['error'])[:160]}")
    feats = data.get("features")
    if not isinstance(feats, list):
        raise ValueError("no features array")
    out = []
    for ft in feats:
        a = (ft or {}).get("attributes") or {}
        owner = "; ".join(s for s in (str(a.get(f) or "").strip() for f in cfg.owner_fields) if s) or None
        flag = a.get(cfg.flag_field)
        flag_str = str(flag).strip() if flag is not None else ""
        out.append({"owner": owner, "present": flag_str == cfg.flag_present, "flag_raw": flag_str or None})
    return out


# ---------------------------------------------------------------------------
# batch lookup (prefetch): many parcels in one layer request, never a different answer
# ---------------------------------------------------------------------------
# The sweep calls prefetch(rows, client) with up to PREFETCH_BATCH due rows before it calls
# verify() on each. prefetch asks the layer `<idfield> IN ('a','b',...)` and files each parcel's
# features under (layer url, id field, id value as queried); verify() reads that entry exactly
# where it would have read the single `<idfield>='a'` reply, and asks the single query itself on
# a miss. What may be filed is decided by complete_attrs() and group_exact() below:
#   * a reply that carries an error, exceededTransferLimit, or TRUNCATION_FLOOR or more features
#     files NOTHING (not the ids it lists, not "no features" for the ids it lacks);
#   * every returned feature must carry, in a queried field, exactly one of the queried ids as
#     queried. A value that differs from a queried id only by case or padding means the server
#     compares more loosely than this code can reproduce, and the whole reply files nothing;
#   * an id that is empty, holds a quote, or equals another id of the batch apart from case or
#     spaces is never batched.
# (vacant_lot_parcel_layers.py imports these helpers: one copy of the rules.)

PREFETCH_BATCH = 100        # rows the sweep hands prefetch() at a time (and the most ids per request)
MAX_URL_CHARS = 1800        # a GET URL above this is not sent: the id list is cut into shorter ones
TRUNCATION_FLOOR = 1000     # a reply this long may have been cut by the server's maxRecordCount
_CACHE_MAX_ENTRIES = 5000
_CACHE_MAX_AGE_S = 3600.0


class BatchCache:
    """key -> value with a use count: take() hands the value out once per row that was
    prefetched for it and then forgets it. Entries verify() never asks for age out, and the
    oldest are dropped past max_entries."""

    def __init__(self, max_entries: int = _CACHE_MAX_ENTRIES, max_age_s: float = _CACHE_MAX_AGE_S) -> None:
        self.max_entries, self.max_age_s = max_entries, max_age_s
        self._d: dict[Any, list] = {}          # key -> [value, uses_left, stored_at]

    def put(self, key: Any, value: Any, uses: int = 1) -> None:
        old = self._d.pop(key, None)           # a fresh answer replaces an old one, for its rows too
        left = old[1] if old and time.monotonic() - old[2] <= self.max_age_s else 0
        self._d[key] = [value, left + max(1, int(uses)), time.monotonic()]
        while len(self._d) > self.max_entries:
            del self._d[next(iter(self._d))]

    def take(self, key: Any) -> Any:
        """The filed value, or None when there is none (a filed "no features" is [], not None)."""
        e = self._d.get(key)
        if e is None:
            return None
        if time.monotonic() - e[2] > self.max_age_s:
            del self._d[key]
            return None
        e[1] -= 1
        if e[1] <= 0:
            del self._d[key]
        return e[0]

    def clear(self) -> None:
        self._d.clear()

    def __len__(self) -> int:
        return len(self._d)


def _loose(v: Any) -> str:
    """What a lenient server comparison might treat as one id: case, spaces, and (for an
    all-digit id on a numeric field) leading zeros."""
    s = "".join(str(v).split()).casefold()
    return (s.lstrip("0") or "0") if s.isdigit() else s


def batchable_ids(ids: Iterable[str]) -> list[str]:
    """The ids one IN (...) list may hold, in first-seen order, each once."""
    uniq = list(dict.fromkeys(i for i in ids if i and i == i.strip() and "'" not in i))
    seen = Counter(_loose(i) for i in uniq)
    return [i for i in uniq if seen[_loose(i)] == 1]


def in_list(ids: Iterable[str]) -> str:
    return "(" + ",".join(f"'{i}'" for i in ids) + ")"


def chunk_ids(ids: list[str], url_for: Callable[[list[str]], str]) -> list[list[str]]:
    """`ids` cut into lists of at most PREFETCH_BATCH whose url_for(list) fits MAX_URL_CHARS.
    An id whose own URL does not fit is left out (the single query asks for it)."""
    chunks: list[list[str]] = []
    cur: list[str] = []
    for i in ids:
        if len(url_for([i])) > MAX_URL_CHARS:
            continue
        if cur and (len(cur) >= PREFETCH_BATCH or len(url_for(cur + [i])) > MAX_URL_CHARS):
            chunks.append(cur)
            cur = []
        cur.append(i)
    if cur:
        chunks.append(cur)
    return chunks


def complete_attrs(data: Any, limit: int = TRUNCATION_FLOOR) -> Optional[list[dict]]:
    """The attribute dicts of a layer reply that is provably whole, else None."""
    if not isinstance(data, dict) or data.get("error") or data.get("exceededTransferLimit"):
        return None
    feats = data.get("features")
    if not isinstance(feats, list) or len(feats) >= min(limit, TRUNCATION_FLOOR):
        return None
    out = []
    for ft in feats:
        a = ft.get("attributes") if isinstance(ft, dict) else None
        if not isinstance(a, dict):
            return None
        out.append(a)
    return out


def group_exact(attrs: list[dict], fields: tuple, ids: list[str]) -> Optional[dict[str, list[dict]]]:
    """{queried id: [attrs, in reply order]} (an id with no feature maps to []), or None when a
    feature cannot be placed with certainty (see the rules above)."""
    out: dict[str, list[dict]] = {i: [] for i in ids}
    loose = {_loose(i) for i in ids}
    for a in attrs:
        placed = False
        for f in fields:
            v = a.get(f)
            if v is None:
                continue
            if isinstance(v, (bool, float)):    # no id is queried in a form this could be matched to
                return None
            sv = str(v)
            if sv in out:
                if not any(a is x for x in out[sv]):
                    out[sv].append(a)
                placed = True
            elif _loose(sv) in loose:
                return None
        if not placed:
            return None
    return out


_CACHE = BatchCache()


def batch_url(cfg: _County, field: str, ids: list[str]) -> str:
    """layer_url()'s request with `field IN (...)` in place of `field='...'`."""
    return cfg.layer_url + "?" + urlencode({"where": f"{field} IN {in_list(ids)}",
                                            "outFields": cfg.out_fields,
                                            "returnGeometry": "false", "f": "json"})


def _target(row: dict) -> tuple[Optional[_County], str]:
    """(county config, parcel id) verify() asks the layer about; the id is '' when it asks
    nothing."""
    cfg = COUNTIES.get(str(row.get("county") or "").strip().lower())
    pid = str(row.get("parcel_id") or "").strip()
    # '0' (863 board rows, 846 addresses) is a placeholder, not a parcel: asking the layer
    # for it answered with whatever parcel carries that id
    if cfg is None or not pid or not pid.strip("0 -."):
        return cfg, ""
    return cfg, pid


async def _prefetch_field(client, cfg: _County, field: str, uses: dict[str, int]) -> list[str]:
    """File the features of every id of `uses` by `field`; returns the ids filed with none."""
    empty: list[str] = []
    for chunk in chunk_ids(batchable_ids(uses), lambda ids: batch_url(cfg, field, ids)):
        attrs = complete_attrs(await client.get_json(batch_url(cfg, field, chunk)))
        grouped = group_exact(attrs, (field,), chunk) if attrs is not None else None
        if grouped is None:
            continue
        parsed = {pid: parse_features({"features": [{"attributes": a} for a in fa]}, cfg)
                  for pid, fa in grouped.items()}
        for pid, feats in parsed.items():
            _CACHE.put((cfg.layer_url, field, pid), feats, uses[pid])
            if not feats:
                empty.append(pid)
    return empty


async def prefetch(rows: list[dict], client) -> None:
    """Look up the parcels of `rows` in as few layer requests as their ids fit (primary id
    field; then the fallback field for the ids the primary did not find, as _query_by_id does)
    and file the answers for verify(). Never raises: after a failed request the rest of that
    county's ids are left to verify()'s own single queries."""
    wanted: dict[str, Counter] = {}
    try:
        for row in rows or ():
            cfg, pid = _target(row)
            if cfg is not None and pid:
                wanted.setdefault(str(row.get("county") or "").strip().lower(), Counter())[pid] += 1
    except Exception:  # noqa: BLE001
        return
    for county, uses in wanted.items():
        cfg = COUNTIES[county]
        try:
            empty = await _prefetch_field(client, cfg, cfg.id_fields[0], uses)
            if empty and len(cfg.id_fields) > 1:
                await _prefetch_field(client, cfg, cfg.id_fields[1], {p: uses[p] for p in empty})
        except Exception:  # noqa: BLE001 - nothing filed from the failed reply; verify() asks itself
            continue


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def _res(verdict: str, evidence: dict) -> VerificationResult:
    return result(SIGNAL, verdict, evidence, source=SOURCE, version=VERSION, verifier=_NAME)


async def _features_by(client, cfg: _County, field: str, pid: str, batched: list) -> list[dict]:
    feats = _CACHE.take((cfg.layer_url, field, pid))
    if feats is not None:
        batched.append(field)
        return feats
    return parse_features(await client.get_json(layer_url(cfg, field, pid)), cfg)


async def _query_by_id(client, cfg: _County, pid: str, batched: Optional[list] = None) -> list[dict]:
    """The parcel's features by the primary id field, then the fallback field when the primary
    finds nothing -- the same order each scraper's own two-tier id already uses. A URL a replay
    has no recording for (LookupError) is never retried on the fallback. Each of the two lookups
    is answered from prefetch()'s filed reply when there is one for exactly this field and id
    (`batched` then names the field), else by its own request."""
    batched = [] if batched is None else batched
    feats = await _features_by(client, cfg, cfg.id_fields[0], pid, batched)
    if feats or len(cfg.id_fields) < 2:
        return feats
    return await _features_by(client, cfg, cfg.id_fields[1], pid, batched)


async def verify(row: dict, client) -> VerificationResult:
    county = str(row.get("county") or "").strip().lower()
    cfg, pid = _target(row)
    ev: dict[str, Any] = {"county": county.title() if cfg else row.get("county")}
    if cfg is None or not pid:
        return _res("unconfirmed", {**ev, "reason": "parcel_unresolvable", "parcel_id": row.get("parcel_id")})
    ev["parcel_id"] = pid
    batched: list = []
    try:
        feats = await _query_by_id(client, cfg, pid, batched)
    except Exception as exc:  # noqa: BLE001
        return _res("unconfirmed", {**ev, "reason": "layer_unreadable",
                                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"})
    if batched:
        ev["batched"] = True        # a lookup was answered from prefetch()'s IN (...) reply
    if not feats:
        return _res("unconfirmed", {**ev, "reason": "parcel_not_in_county_layer"})
    # several parcels can answer one id (a board parcel id snapped from a map point is shared by
    # every address near it): read the one whose owner is this row's, when there is one
    order = {"same": 0, "partial": 1, None: 2, "different": 3}
    # ... and among parcels of one owner, the one that has the flag: `stale` then means that no
    # parcel of this owner under the id has it (v1 read whichever came first)
    f = min(feats, key=lambda x: (order.get(owner_match(row.get("owner_name"), x["owner"]), 2),
                                  not x["present"]))
    ev.update(flag_field=cfg.flag_field, flag_present_today=f["present"], features=len(feats))
    om = owner_match(row.get("owner_name"), f["owner"])
    if om is not None:
        ev["owner_match"] = om
    if f["present"]:
        if om == "different":
            ev["reason"] = "owner_differs_relief_present"
            return _res("unconfirmed", ev)
        if om == "partial" and len(feats) > 1:
            # a shared surname picked out of several parcels is not this row's owner on record
            ev["reason"] = "owner_partial_among_several_parcels"
            return _res("unconfirmed", ev)
        ev["basis"] = "exemption_on_record"
        return _res("confirmed", ev)
    if om in ("different", "partial"):
        # 2026-12-24: 1,148 rows were suppressed by a "flag cleared" answer about a parcel whose
        # owner is not the row's owner (shared, map-snapped parcel ids: one parcel id on up to
        # dozens of addresses). The parcel found is somebody else's, so its missing flag says
        # nothing about this row's claim.
        ev["reason"] = "owner_differs_flag_absent"
        return _res("unconfirmed", ev)
    ev["basis"] = "homestead_flag_cleared"
    return _res("stale", ev)
