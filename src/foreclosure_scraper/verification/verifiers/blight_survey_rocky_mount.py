"""vacant_structure, Rocky Mount 2025 survey rows that are NOT dilapidated (source
"counties_generic.arcgis_distress.rocky_mount_blight_survey_2025", classes deteriorated and/or
vacant_boarded).

WHY THIS EXISTS (card t_356c00a9, from t_f1a316f8's survey): 138 WARM rows of this producer had no
verifier. condemned_rocky_mount.py covers only rows carrying `raw.condemned` (class dilapidated).
The rest are "vacant and boarded" (raw.vacancy, WARM) or "deteriorated" (raw.distressed) parcels.

THE SOURCE: the four other public ArcGIS Online layers of the same 2025 survey the scraper reads
(rocky_mount_blight_survey.LAYERS, klass deteriorated / vacant_boarded; anonymous, no login, no
CAPTCHA). Live counts 2026-12-24: Edgecombe deteriorated 147, Nash deteriorated 64, Edgecombe
vacant-boarded 139, Nash vacant-boarded 85. Each layer is small, so it is loaded whole once per
sweep run through _arcgis_layer.layer_for().

THE CLAIM: "this parcel is on the survey's list for the class the row carries". The row's own
`raw.blight_survey.classes` names the classes; only the layers of those classes (minus dilapidated,
which condemned_rocky_mount owns) are consulted. Matching mirrors the scraper's `parcel_of()`/`_key()`:
PARNO, then ALTPARNO, then the normalized SITEADD.

VERDICTS (same logic and same reason as condemned_rocky_mount.py: this is a one-time survey with no
status column, so being on the layer IS the claim):
  confirmed    the parcel is on at least one of its class layers
  stale        it is on none and the layer has been republished since the row was first seen
  unconfirmed  a layer is incomplete or failed, the row has no parcel id and no address, or it is
               missing from a layer that has not been republished since first_seen (the publisher
               may simply not have touched it). Never "refuted": a row that this module applies to
               was by definition built from this layer.
Evidence: layer health and edit stamps, the matched PARNO/ALTPARNO/SITEADD, the class names. Never
OWNNAME or any mailing column (not even requested).
No GOVERNS: nothing leaves scoring until the owner decides what a dropped survey row removes.
TTL 60 days, retry 14 (a quarterly-cadence static survey).
"""
from __future__ import annotations

from datetime import timezone
from typing import Any, Optional

from ..core import VerificationResult, parse_ts, result
from . import _arcgis_layer as agl

SIGNAL = "vacant_structure"
VERSION = "v1"
TTL_DAYS = 60
RETRY_DAYS = 14
ROW_SOURCE = "counties_generic.arcgis_distress.rocky_mount_blight_survey_2025"
SOURCE = "Rocky Mount NC 2025 deteriorated / vacant-boarded survey (ArcGIS Online)"
_NAME = __name__.rsplit(".", 1)[-1]
_BASE = "https://services.arcgis.com/mmindpmdbSZXPVNc/arcgis/rest/services/"
#: (county lower, class) -> layer URL; the scraper's own LAYERS minus the dilapidated pair.
_LAYERS: dict[tuple[str, str], str] = {
    ("edgecombe", "deteriorated"): _BASE + "Edgecombe_Deteriorated_Parcels_2025/FeatureServer/1",
    ("nash", "deteriorated"): _BASE + "Nash_Deteriorated_Parcels_2025/FeatureServer/1",
    ("edgecombe", "vacant_boarded"): _BASE + "edgecombe_vacant_boarded_2025_2/FeatureServer/0",
    ("nash", "vacant_boarded"): _BASE + "nash_vacant_boarded_2025_2/FeatureServer/0",
}
_FIELDS = "PARNO,ALTPARNO,SITEADD"
_COUNTIES = {c for c, _ in _LAYERS}


def _raw(row: dict) -> dict:
    r = row.get("raw")
    return r if isinstance(r, dict) else {}


def _classes(row: dict) -> list[str]:
    cl = (_raw(row).get("blight_survey") or {}).get("classes")
    cl = cl if isinstance(cl, list) else []
    return [c for c in cl if c in ("deteriorated", "vacant_boarded")]


def applies(row: dict) -> bool:
    if row.get("source") != ROW_SOURCE or _raw(row).get("condemned"):
        return False
    return (str(row.get("county") or "").strip().lower() in _COUNTIES) and bool(_classes(row))


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, ev, source=SOURCE, version=VERSION, verifier=_NAME)


def _clean(v: Any) -> Optional[str]:
    s = str(v).strip() if v not in (None, "") else None
    return s or None


def _index(snap) -> dict:
    idx = snap.cache.get("by_key")
    if idx is None:
        idx = {}
        for a in snap.rows:
            for k in (_clean(a.get("PARNO")), _clean(a.get("ALTPARNO"))):
                if k:
                    idx.setdefault(k, a)
            site = _clean(a.get("SITEADD"))
            if site:
                idx.setdefault("a:" + site.lower(), a)
        snap.cache["by_key"] = idx
    return idx


async def verify(row: dict, client) -> VerificationResult:
    county = str(row.get("county") or "").strip().lower()
    classes = _classes(row)
    ev: dict[str, Any] = {"county": row.get("county"), "classes": classes}
    pid = _clean(row.get("parcel_id"))
    site = _clean(row.get("street_address"))
    if not classes or county not in _COUNTIES:
        ev["reason"] = "unknown_county_or_class"
        return _res("unconfirmed", ev)
    if not pid and not site:
        ev["reason"] = "no_identity"
        return _res("unconfirmed", ev)
    snaps = []
    for cl in classes:
        url = _LAYERS.get((county, cl))
        if url is None:
            continue
        snap = await agl.layer_for(client, url, out_fields=_FIELDS, order_by="PARNO")
        if not snap.complete:
            ev["reason"] = snap.health
            ev["layer_class"] = cl
            return _res("unconfirmed", ev)
        snaps.append((cl, snap))
    if not snaps:
        ev["reason"] = "unknown_county_or_class"
        return _res("unconfirmed", ev)
    ev["layers_read"] = [{"class": cl, "layer_count": s.count, "layer_data_last_edit": s.data_last_edit}
                         for cl, s in snaps]
    for cl, snap in snaps:
        idx = _index(snap)
        m = idx.get(pid) if pid else None
        if m is None and site:
            m = idx.get("a:" + site.lower())
        if m is not None:
            ev["matched_class"] = cl
            ev["matched"] = {"PARNO": m.get("PARNO"), "ALTPARNO": m.get("ALTPARNO"),
                             "SITEADD": m.get("SITEADD")}
            return _res("confirmed", ev)
    first_seen = parse_ts(row.get("first_seen"))
    edits = [parse_ts(s.data_last_edit) for _, s in snaps if s.data_last_edit]
    republished = False
    if first_seen and edits:
        fs = first_seen if first_seen.tzinfo else first_seen.replace(tzinfo=timezone.utc)
        republished = any((e if e.tzinfo else e.replace(tzinfo=timezone.utc)) > fs for e in edits if e)
    ev["reason"] = "dropped_off_layer" if republished else "not_on_layer_yet_unrepublished"
    return _res("stale" if republished else "unconfirmed", ev)
