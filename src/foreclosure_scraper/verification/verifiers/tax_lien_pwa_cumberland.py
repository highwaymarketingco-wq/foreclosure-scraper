"""tax_lien, Cumberland County NC: the county's own PTS Public Web Access bill search
(taxpwa.co.cumberland.nc.us/publicwebaccess), read exactly as tax_lien_pwa reads Randolph's and
Mecklenburg's.

A module of its own only so the sweep keeps Cumberland's name, ledger entries and rest state apart
from the other two counties': the sweep rests a VERIFIER when its source fails a machine
(var/verify_resting.json), and one county's outage must not hold another county's rows. The pages,
the form, the grid parser and every verdict rule are tax_lien_pwa's (its module docstring is the
reference); this module adds no logic. tax_lien_pwa.applies() leaves Cumberland rows to this one
(tax_lien_pwa.OWN_MODULE), so the two never overlap.

WHY (2026-12-24). 3,634 Cumberland rows (the county's advertisement list,
counties_nc.cumberland_delinquent_tax) carried a tax claim no verifier took. Live check of 10 list
rows that day: 5 still owed, 5 paid since the June list.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Optional

from ..core import VerificationResult
from . import _tax_common as tc
from . import tax_lien_pwa as _pwa

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = _pwa.TTL_DAYS
RETRY_DAYS = _pwa.RETRY_DAYS
SOURCE = "PTS Public Web Access bill search (Cumberland County NC)"
GOVERNS = tc.GOVERNS
governs_for = tc.governs_for
priority = tc.flag_priority
ROW_SUMMARY_EXCLUDE = _pwa.ROW_SUMMARY_EXCLUDE
TRANSIENT_REASONS = _pwa.TRANSIENT_REASONS

COUNTY = "cumberland"
_NAME = __name__.rsplit(".", 1)[-1]


def applies(row: dict) -> bool:
    if str(tc.g(row, "state") or "").strip().upper() != "NC":
        return False
    portal = _pwa.portal_of(row)
    if portal is None or portal.county.lower() != COUNTY:
        return False
    return tc.claims_property_tax(row, _pwa._own_block(row, portal))


async def verify(row: dict, client, *, today: Optional[date] = None) -> VerificationResult:
    res = await _pwa.verify(row, client, today=today)
    return replace(res, verifier=_NAME, verifier_version=VERSION, source=SOURCE)
