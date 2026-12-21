"""divorce_notice, South Carolina: labelled `wall`, never queried. A confirmed divorce CLAIM
(raw['divorce'] with case_count/cases) is a different thing and is NOT in scope here -- see
below.

FIXED 2026-12-21 (gap_matrix classification audit, follow-up to the lt_lis_pendens/Charleston
and gap_matrix.py "divorce" Spec fixes): this verifier used to also answer `wall` for every SC
row carrying a positive raw['divorce'] claim, on the premise that "no code here queries [SC
Public Index], ever." That premise was already wrong and already fixed once, for gap_matrix.py's
sibling "divorce" Spec, on 2026-12-02 (see that Spec's own comment in scripts/gap_matrix.py):
enrichment_sc_divorce.py queries FCCMS PublicPersonSearch live, default-on, for all 46 SC
counties, free/no-CAPTCHA/login/paywall -- the exact source whose absence this verifier's old
docstring assumed. A row with a positive raw['divorce'] claim did not fail verification and was
not left unqueried: it IS the live FCCMS search result. Wall-labelling it on top of that was
backwards -- it overrode an already-confirmed hit with "not independently verifiable." This
verifier no longer applies to those rows at all; FINDINGS.md #7's true-positive-rate concern
(0.0% of n=58/5,052 sampled) is the scorer's job (distress_score._divorce_signal already
requires a positive middle-name agreement), not a reason to wall a verified search result.

What remains genuinely walled: bulk NEW-lead discovery straight from SC Public Index
(publicindex.sccourts.org, listing_type == divorce_notice) -- a separate, still-real technical
wall (an F5/Shape JS "Client Challenge" bot detector, not a ToS restriction), per the same
gap_matrix.py comment. FCCMS's PublicPersonSearch only looks up a party name already on hand;
it is not a bulk/date-indexed feed and cannot surface this kind of lead.

The template for any walled source: WALL = True, GOVERNS = (), verify() returns
result(..., "wall", {"reason": ...}) without touching `client`. A per-lead human check of a
specific case is the human lane's job (verification_human_lane.py covers NC eCourts / NC SOS).
"""
from __future__ import annotations

from typing import Optional

from ..core import VerificationResult, result

SIGNAL = "divorce"
VERSION = "v2"
TTL_DAYS = 365         # nothing changes until the wall does; re-labelled yearly
SOURCE = "publicindex.sccourts.org"
GOVERNS: tuple[str, ...] = ()
WALL = True
#: the ledger is public; a divorce party's name is theirs to redact, not publish (found
#: 2026-10-13 alongside the same gap in avalon_tax.py: all 198 entries in the committed,
#: public divorce ledger had leaked a real owner_name because this verifier never set this)
ROW_SUMMARY_EXCLUDE = ("owner_name",)

_NAME = __name__.rsplit(".", 1)[-1]
REASON = ("SC Public Index restricts bulk/automated querying in its terms of use; not queried "
          "by code. Check a specific case by hand at publicindex.sccourts.org.")


def _divorce(row: dict) -> Optional[dict]:
    raw = row.get("raw") if isinstance(row.get("raw"), dict) else {}
    dv = raw.get("divorce")
    return dv if isinstance(dv, dict) else None


def applies(row: dict) -> bool:
    """SC divorce_notice rows only -- the bulk NEW-lead-discovery feed from SC Public Index,
    still genuinely walled. A row with a positive raw['divorce'] claim is NOT in scope: that
    claim is itself the result of enrichment_sc_divorce.py's live FCCMS search, already
    verified by the source that produced it (see module docstring)."""
    if str(row.get("state") or "").strip().upper() != "SC":
        return False
    return row.get("listing_type") == "divorce_notice"


async def verify(row: dict, client=None) -> VerificationResult:
    dv = _divorce(row) or {}
    cases = [c.get("case_number") for c in (dv.get("cases") or []) if isinstance(c, dict)]
    return result(SIGNAL, "wall", {"reason": REASON, "case_count": dv.get("case_count"),
                                   "case_numbers": [c for c in cases if c][:5]},
                  source=SOURCE, version=VERSION, verifier=_NAME)
