"""Shared SC Public Index Common Pleas subtype -> ListingType/lane mapping.

Used identically by scrapers/national/sc_public_index.py (the 44-county nodriver
lane and Charleston) and scrapers/counties_sc/sc_public_index.py (the direct
county-by-county lane) -- one function, one set of rules, so the two paths can
never silently diverge on what a given Case Sub-Type means.

2026-12-22 revision (operator ruling, after the first subtype-driven cut lumped
every non-foreclosure/non-judgment civil subtype into LIEN_CLAIM): a pending
debt suit, car-accident claim, breach of contract or personal-injury case is
real court activity against the DEFENDANT, but it is not a claim of any kind on
the property itself -- LIEN_CLAIM is reserved for an actual lien docketed
against the property (a mechanic's / contractor's / supplier's / HOA lien, per
its own definition in models.py), not a catch-all for "any civil case we don't
otherwise classify." The generic bucket is ListingType.UNKNOWN with the real
subtype preserved as civil_case_subtype (a fact, not a lead signal) and a
not_a_lead_reason explaining why.

Property-related civil actions (partition, possession, quiet title, adverse
possession, lis pendens, "real prop/other") stay in the scored LIS_PENDENS lane
-- they directly concern title or possession of the property itself, unlike
the generic-civil examples above, and were already treated as real leads by
Charleston's own charleston_lane() lanes before this module existed; this
revision does not touch that.
"""
from __future__ import annotations

from dataclasses import dataclass

from .models import ListingType

#: Charleston's existing judgment-lien source slug, reused by both scrapers so a
#: judgment subtype always lands the same way regardless of which lane found it.
JUDGMENT_LIEN_SOURCE = "national.sc_public_index.judgment_lien"


@dataclass(frozen=True)
class SubtypeLane:
    """One Case Sub-Type's classification. listing_type is None when the input
    gave neither subtype nor case_type -- the caller's existing default (today's
    blanket LIS_PENDENS, for a row with no Subtype column at all) applies."""
    listing_type: ListingType | None
    source_override: str | None = None  # JUDGMENT_LIEN_SOURCE for a judgment
    foreclosure_stage: str | None = None
    not_a_lead_reason: str | None = None
    caution_flag: bool = False
    civil_case_subtype: str | None = None


_PROPERTY_CIVIL_RE = (
    "partition", "possession", "quiet title", "adverse possession",
    "lis pendens", "real prop",
)


def classify_sc_subtype(subtype: str | None, case_type: str = "") -> SubtypeLane:
    """Map one Common Pleas case's Subtype (and Type) text to a SubtypeLane.

    First-match-wins, most specific first. subtype/case_type are matched
    case-insensitively on substring, mirroring the loose GridView text (e.g.
    "Foreclosure 420", "Transcript Judg 740" -- note "Judg", not the full word
    "Judgment", on some SC subtypes)."""
    s = f"{subtype or ''} {case_type or ''}".strip().lower()
    if not s:
        return SubtypeLane(listing_type=None)

    if "foreclosure" in s:
        return SubtypeLane(listing_type=ListingType.LIS_PENDENS, foreclosure_stage="suit filed")

    # "judg" (not the full word) also catches SC's own abbreviated subtypes
    # "Transcript Judg 740" / "Magistrate Judg 720" -- "judgment" alone missed
    # both, letting an entered judgment fall through to the generic civil
    # bucket below instead of the lien-evidence lane.
    if "judg" in s:
        return SubtypeLane(listing_type=ListingType.DISTRESSED, source_override=JUDGMENT_LIEN_SOURCE)

    # A mechanic's/contractor's/supplier's/HOA lien IS the thing ListingType.LIEN_CLAIM
    # was defined for (models.py) -- stays lien evidence, not the generic civil bucket.
    if "mechanic" in s and "lien" in s:
        return SubtypeLane(listing_type=ListingType.LIEN_CLAIM)

    if "condemn" in s:
        return SubtypeLane(
            listing_type=ListingType.UNKNOWN,
            caution_flag=True,
            not_a_lead_reason="condemnation case — caution, review before use",
        )

    if "forfeit" in s:
        return SubtypeLane(
            listing_type=ListingType.UNKNOWN,
            not_a_lead_reason="forfeiture case, not a property matter",
        )

    if any(t in s for t in _PROPERTY_CIVIL_RE):
        return SubtypeLane(listing_type=ListingType.LIS_PENDENS)

    # Generic civil: debt collection, motor vehicle accident, breach of
    # contract, personal injury, and anything else unmapped. Real court
    # activity against the defendant, but not a claim on THIS property.
    return SubtypeLane(
        listing_type=ListingType.UNKNOWN,
        civil_case_subtype=(subtype or case_type or "").strip() or None,
        not_a_lead_reason="civil case, not a property matter",
    )
