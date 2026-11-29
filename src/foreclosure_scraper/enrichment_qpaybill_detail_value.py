"""Restates raw['qpaybill_roll']['detail']['assessed_value'] onto the shared top-level
Listing.assessed_value field -- a pure, no-network restatement, same shape as
enrichment_qpaybill_multiyear_tax.py's multi-year fix for the same vendor.

WHY THIS EXISTS. qpaybill_delinquent_roll.py's detail pass (QPAYBILL_ROLL_DETAIL=1, the
default) already fetches a per-parcel detail page for up to DETAIL_MAX rows per run and
writes raw['qpaybill_roll']['detail'] with real appraised_value/assessed_value/
assessment_ratio_pct/acres/buildings/etc -- live-confirmed 2026-11-29 on a real Cherokee
County row (POOLE BILLY RAY, 234 WHITE PLAINS RD: appraised_value 27700.0, assessed_value
1660.0, assessment_ratio_pct 6 -- 27700 * 0.06 = 1662, matches). Nothing ever read this
block back out. Live-checked board-wide: 14,769/39,355 qpaybill_roll rows across all 29 SC
qpaybill counties already carry a real detail block, and 2,225 of those have NO value in
either of the Listing's own market_value/tax_value/assessed_value fields at all --
assessed_value sits unused in the raw sub-key for all of them.

assessed_value maps directly onto the Listing's own dedicated `assessed_value` field (a
separate field from market_value/tax_value in this project's schema, models.py) -- no unit
conversion or field-choice ambiguity. appraised_value and acres are NOT restated here:
appraised_value would need a market_value-vs-tax_value judgment call this module's narrow
scope doesn't need to make, and acres came back as a string in inconsistent formats
(".00" on the one sampled row) not yet validated across a wider sample -- a future,
separate pass can add either if useful.

Free, no network, no cap needed -- the source data is already on the row. Idempotent: a row
that already carries assessed_value is left untouched (fill-only-if-empty).
"""
from __future__ import annotations

from typing import Any, Iterable

import structlog

from .models import Listing

log = structlog.get_logger()

SOURCE_KEY = "qpaybill_roll"


def enrich_qpaybill_detail_value(listings: Iterable[Listing]) -> dict[str, int]:
    stats = {"eligible": 0, "filled_assessed_value": 0}
    for li in listings:
        raw = li.raw
        if not isinstance(raw, dict):
            continue
        qr = raw.get(SOURCE_KEY)
        if not isinstance(qr, dict):
            continue
        detail = qr.get("detail")
        if not isinstance(detail, dict):
            continue
        av = detail.get("assessed_value")
        if not isinstance(av, (int, float)) or av <= 0:
            continue
        stats["eligible"] += 1
        if li.assessed_value:
            continue
        li.assessed_value = float(av)
        stats["filled_assessed_value"] += 1
    log.info("qpaybill_detail_value.done", **stats)
    return stats
