"""vacant_lot, the three standalone county/city ArcGIS vacant-parcel producers (the biggest slice
of the 2026-12-21 wall-audit's reclassified "status claim" bucket): is this parcel still read as
unimproved/vacant on a freshly re-queried copy of the SAME layer the scraper itself reads?

counties_nc.transylvania_vacant, counties_sc.spartanburg_vacant, counties_nc.gaston_vacant --
NOT one arcgis_distress_layers.py Layer registry entry each (unlike code_enforcement_adl.py's
family, which reads that shared registry live): each of these three is its own standalone
scraper module with its own URL/field layout, so this module keeps its own small `_SOURCES`
table instead, the same "named explicitly, pointed at a layer" idiom code_enforcement_adl.py
uses for the one Lincoln archive tag its own registry read cannot discover.

WHY THIS IS A STATUS CLAIM, NOT SOURCE-ATTESTED (2026-12-21 wall-audit rule): "unimproved as of
the scraper's last read" can become untrue the moment the owner builds, and each of these three
scrapers' own module docstring frames the signal that way (transylvania_vacant.py: "BUILDING_V=0
... today"; spartanburg_vacant.py's layer is literally named allvacant, a filtered view that
drops a parcel the moment it stops qualifying). A free re-check exists: the identical public,
anonymous ArcGIS layer each scraper already reads, re-queried live.

TWO DIFFERENT RE-CHECK TRANSPORTS, BY LAYER SIZE (live-counted 2026-12-21, unfiltered
`where=1=1`, `returnCountOnly`):
  spartanburg_vacant   5,014 total features -- IS the already-filtered "allvacant" layer itself
                       (scraper's own module docstring), small enough to load whole once per
                       sweep run and share across every row (`_arcgis_layer.layer_for()`, the
                       same idiom code_enforcement_adl.py uses).
  transylvania_vacant  31,837 total parcels on the SAME layer the scraper's own BUILDING_V=0
                       predicate filters client-of-this-verifier-side -- too big to load whole
                       every sweep run just to answer a handful of rows (the exact threshold
                       `_arcgis_layer.py`'s own docstring sets: "a county-wide roll too big to
                       cache whole"). One targeted per-row query instead
                       (`_arcgis_layer.query_one()`, the idiom the `condemned` family already
                       uses for Spartanburg's own 183,465-row CAMA roll and Greenwood's 39,554).
  gaston_vacant        118,259 total parcels on the same shared countywide parcel service --
                       same reasoning, same per-row query_one() transport.

PER-SOURCE VACANCY TEST (live field semantics, read from each scraper's own module/field
comments -- see `_SOURCES` below for the live URL and key field):
  transylvania_vacant   BUILDING_V (numeric) == 0 is the scraper's own `_WHERE` predicate --
                        re-tested live on the SAME field, SAME meaning.
  spartanburg_vacant    presence on this already-filtered layer at all IS the claim; there is
                        no separate per-row vacancy column to re-read.
  gaston_vacant         VacantImpro (text) == 'Vacant' is the scraper's own `_WHERE` predicate,
                        re-tested live on the SAME field.

VERDICTS:
  confirmed    the parcel is still found and still reads vacant by the test above.
  stale        the parcel is still found but no longer reads vacant (built, or Gaston's own
               VacantImpro flipped to something else) -- same "built since the snapshot" meaning
               a code_enforcement case reading closed has.
  refuted      the parcel is no longer found at all (split, merged, retired, or simply dropped
               from an already-filtered view like Spartanburg's) -- the same "no_case_on_layer"
               meaning code_enforcement_adl.py gives a refuted verdict for; `query_one()`'s own
               "[] = asked and empty" answer, never confused with "could not be asked".
  unconfirmed  no parcel id on the row (no_identity); the lookup itself failed or (for the
               whole-layer sources) came back incomplete (layer_unavailable/layer_incomplete/
               layer_empty/query_failed, the fetch's own health, kept on the transient retry
               cadence, never guessed at as refuted).

Evidence is a whitelist: no owner name, no mailing address, no phone -- only the parcel id, the
lookup's own fetch/health evidence, and the one vacancy field each source's own test reads.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Optional

from ..core import VerificationResult, result
from . import _arcgis_layer as agl

SIGNAL = "vacant_lot"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 7
SOURCE = "county/city ArcGIS vacant-parcel layers (per-source field, see module docstring)"
GOVERNS = ()
ROW_SUMMARY_EXCLUDE = ("owner_name",)
TRANSIENT_REASONS = ("layer_unavailable", "layer_incomplete", "layer_empty", "query_failed")
_NAME = __name__.rsplit(".", 1)[-1]


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _esc(v: str) -> str:
    return v.replace("'", "''")


@dataclass(frozen=True)
class _Source:
    state: str
    county: str
    layer: str                       # base layer URL, no trailing /query
    key_fields: tuple               # ArcGIS field name(s) that can carry the parcel id
    out_fields: tuple               # explicit column allowlist (no owner/mailing/phone)
    is_vacant: Callable[[dict], bool]
    whole_layer: bool                # True: layer_for() (small, dedicated); False: query_one()
                                     # per row (shared countywide parcel service, too big to load)


_SOURCES: dict[str, _Source] = {
    "counties_nc.transylvania_vacant": _Source(
        state="NC", county="Transylvania",
        layer="https://gis.transylvaniacounty.org/server/rest/services/Parcels/FeatureServer/2",
        key_fields=("PIN",), out_fields=("PIN", "BUILDING_V"),
        is_vacant=lambda a: _num(a.get("BUILDING_V")) == 0,
        whole_layer=False,
    ),
    "counties_sc.spartanburg_vacant": _Source(
        state="SC", county="Spartanburg",
        layer=("https://services9.arcgis.com/HoRra3ATPLGmyjn6/arcgis/rest/services/"
               "City_Owned_and_Vacant_Properties/FeatureServer/0"),
        key_fields=("TAXPIN",), out_fields=("TAXPIN",),
        is_vacant=lambda a: True,   # presence on this already-filtered layer IS the claim
        whole_layer=True,
    ),
    "counties_nc.gaston_vacant": _Source(
        state="NC", county="Gaston",
        layer="https://gis.gastoncountync.gov/publicgis/rest/services/PublicGIS/Parcels/MapServer/11",
        key_fields=("PIN", "PID"), out_fields=("PIN", "PID", "VacantImpro"),
        is_vacant=lambda a: str(a.get("VacantImpro") or "").strip().lower() == "vacant",
        whole_layer=False,
    ),
}


def applies(row: dict) -> bool:
    src = _SOURCES.get(str(row.get("source") or ""))
    if src is None:
        return False
    if str(row.get("state") or "").strip().upper() != src.state:
        return False
    if str(row.get("county") or "").strip().replace(" County", "").lower() != src.county.lower():
        return False
    return bool(str(row.get("parcel_id") or "").strip())


def _index(snap, src: _Source) -> dict:
    """whole_layer sources only: snap.rows -> {key: attrs}, built once and cached on the
    snapshot (agl.layer_for()'s own per-run cache already keys the snapshot by `client`)."""
    idx = snap.cache.get("by_pin")
    if idx is None:
        idx = {}
        for a in snap.rows:
            for kf in src.key_fields:
                v = str(a.get(kf) or "").strip()
                if v:
                    idx[v] = a
        snap.cache["by_pin"] = idx
    return idx


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


async def verify(row: dict, client: Any, *, today: Optional[date] = None) -> VerificationResult:
    src = _SOURCES.get(str(row.get("source") or ""))
    pin = str(row.get("parcel_id") or "").strip()
    ev: dict[str, Any] = {"parcel_id": pin or None}
    if src is None or not pin:
        return _res("unconfirmed", dict(ev, reason="no_identity"))

    if src.whole_layer:
        snap = await agl.layer_for(client, src.layer, out_fields=",".join(src.out_fields),
                                   order_by=src.key_fields[0])
        ev.update(snap.evidence())
        if not snap.complete:
            return _res("unconfirmed", dict(ev, reason=snap.health))
        attrs = _index(snap, src).get(pin)
    else:
        where = " OR ".join(f"{kf}='{_esc(pin)}'" for kf in src.key_fields)
        feats = await agl.query_one(client, src.layer, where=where,
                                    out_fields=",".join(src.out_fields))
        ev["layer"] = src.layer
        if feats is None:
            return _res("unconfirmed", dict(ev, reason="query_failed"))
        attrs = feats[0] if feats else None

    if attrs is None:
        return _res("refuted", dict(ev, reason="not_on_layer"))

    if src.is_vacant(attrs):
        return _res("confirmed", ev)
    return _res("stale", dict(ev, reason="no_longer_vacant"))
