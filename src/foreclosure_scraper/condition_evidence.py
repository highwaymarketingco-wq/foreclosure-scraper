"""Which property condition values are backed by something observed.

A condition tier (move_in_ready / cosmetic / major / gut) is either OBSERVED, with its source
named in raw['condition_source'], or unknown (no value at all). It is never filled from age,
list source or a default. Sources, strongest first:

  vision-HIGH / vision-MEDIUM   the photo grade in raw['vision'] (LOW is not evidence)
  cama                          a distressed condition on the county assessor card
  listing-text                  wording about the structure in the listing's own text

A tier stored without a source is not evidence, whoever wrote it.
"""
from __future__ import annotations

import re

TIERS = ("move_in_ready", "cosmetic", "major", "gut")
VISION_CONFIDENCE = ("HIGH", "MEDIUM")

# Wording about the structure. Narrower than the comp-filter patterns on purpose: "paint",
# "carpet", "pristine" and "turnkey" matched owner, business and street names on the board,
# and "as is" / "cash only" are terms of sale, not an observation of condition.
_TEXT_PATTERNS = (  # most severe first
    ("gut", re.compile(
        r"\b(complete\s+(?:gut|renovation)|tear[\s\-]?down|knockdown|shell\s+only|"
        r"down\s+to\s+(?:the\s+)?studs|fire[\s\-]?damaged|condemned|uninhabitable)\b", re.I)),
    ("major", re.compile(
        r"\b(needs\s+(?:major|substantial|significant)\s+(?:work|repairs)|fixer[\s\-]?upper|"
        r"handyman\s+special|investor\s+special|needs\s+TLC|requires\s+(?:work|repairs?))\b", re.I)),
    ("cosmetic", re.compile(
        r"\b(needs\s+(?:cosmetic|minor)\s+(?:work|updates|TLC)|"
        r"some\s+(?:cosmetic|minor)\s+(?:work|TLC))\b", re.I)),
    ("move_in_ready", re.compile(
        r"\b(move[\s\-]?in\s+ready|recently\s+(?:renovated|updated|remodeled)|"
        r"new\s+(?:roof|hvac|kitchen|bath)|fully\s+(?:renovated|updated))\b", re.I)),
)

_CAMA_TIER = {"unsound": "gut", "dilapidated": "gut", "poor": "major", "very_poor": "major"}


def _vision(raw: dict) -> tuple[str, str] | None:
    v = raw.get("vision")
    if not isinstance(v, dict):
        return None
    tier, conf = v.get("condition_tier"), str(v.get("confidence") or "").upper()
    if tier and str(tier).lower() not in ("null", "none", "unknown") and conf in VISION_CONFIDENCE:
        return tier, f"vision-{conf}"
    return None


def observed_condition(description: str | None, raw: dict | None) -> tuple[str | None, str | None]:
    """(tier, source) from the evidence held on a lead, or (None, None). Never reads the
    stored raw['condition_tier'], so it can be used to check or repair it."""
    raw = raw if isinstance(raw, dict) else {}
    vis = _vision(raw)
    if vis:
        return vis
    cama = raw.get("condition_cama")
    if isinstance(cama, dict):
        tier = _CAMA_TIER.get(cama.get("condition"))
        if tier:
            return tier, "cama"
    parts = [str(description or "")]
    distressed = raw.get("distressed")
    kw = distressed.get("matched_keywords") if isinstance(distressed, dict) else None
    if isinstance(kw, list):
        parts.extend(str(k) for k in kw)
    elif isinstance(kw, str):
        parts.append(kw)
    text = " ".join(parts)
    for tier, pat in _TEXT_PATTERNS:
        if pat.search(text):
            return tier, "listing-text"
    return None, None


def trusted_condition(raw: dict | None) -> tuple[str | None, str | None]:
    """What a reader may show or score: the stored tier only when it names its source, else a
    HIGH/MEDIUM photo grade, else unknown."""
    if not isinstance(raw, dict):
        return None, None
    tier, src = raw.get("condition_tier"), raw.get("condition_source")
    if tier and src:
        return tier, src
    return _vision(raw) or (None, None)
