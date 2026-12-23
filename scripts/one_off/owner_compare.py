"""Owner-name/situs comparison helpers built up over the 2026-12-23 Burke/Cleveland
registry-table and tax-accuracy work (name-match with subset-token/entity/government
handling, situs normalization, a corrected has_independent_identity_fixed() that closes
the raw.gis circularity gap the committed enrichment_owner_mailing.has_independent_identity()
still has -- see docs/HANDOFF.md). Committed here, after the fact, so it is not lost in
scratchpad; not wired into any pipeline. See test_owner_compare_ignores_stamp.py (same
directory) for the one piece of this module's contract that was promoted to a real
guarantee: neither independent_fields_for() nor owner_agrees() can read the
raw.owner_name_source stamp (written by scripts/one_off/apply_blank_owner_name_burke35
-- see its own undo file -- or any future similar fill) back as independent evidence of
itself.
"""
import re

ENTITY_HINTS = ("LLC", "L L C", "INC", "INCORPORATED", "CORP", "CORPORATION", "CO ",
                " CO", "LP", "L P", "LTD", "TRUST", "TRUSTEE", "PARTNERSHIP", "PARTNERS",
                "HOLDINGS", "PROPERTIES", "INVESTMENTS", "ENTERPRISES", "GROUP",
                "ASSOCIATES", "COMPANY", "BANK", "CHURCH", "MINISTR", "FOUNDATION")
GOVERNMENT_HINTS = ("COUNTY OF", "CITY OF", "TOWN OF", "STATE OF", "COUNTY ", "DEPT OF",
                     "DEPARTMENT OF", "UNITED STATES", "USA", "SCHOOL DISTRICT",
                     "BOARD OF EDUCATION", "HOUSING AUTHORITY", "USDA", "HUD")

def _norm(s):
    return re.sub(r"[^A-Z0-9 ]+", " ", str(s or "").upper()).strip()

def _is_entity(name):
    n = _norm(name)
    return any(h in n for h in ENTITY_HINTS)

def _is_government(name):
    n = _norm(name)
    return any(h in n for h in GOVERNMENT_HINTS)

def _surname(name):
    # Take the first joint-owner (split on ; or &), then the part before
    # its comma (county rolls are "LAST, FIRST") -- normalize AFTER
    # splitting, since normalizing first destroys the comma we split on.
    first = re.split(r"[;&]", str(name or ""))[0]
    part = first.split(",")[0] if "," in first else first
    toks = _norm(part).split()
    return toks[0] if toks else None

def classify_owner_of_record_differs(independent_owner, matched_owner):
    """Returns a FACT label (metadata only, nothing scored from it): one of
    'same_surname', 'different_surname', 'entity', 'government', or None if
    there's no independent owner to compare against."""
    if not independent_owner or not matched_owner:
        return None
    if _is_government(matched_owner) or _is_government(independent_owner):
        return "government"
    if _is_entity(matched_owner) or _is_entity(independent_owner):
        return "entity"
    s1, s2 = _surname(independent_owner), _surname(matched_owner)
    if s1 and s2 and s1 == s2:
        return "same_surname"
    return "different_surname"


def _norm_collapse(s):
    import re as _re
    return _re.sub(r"\s+", " ", _norm(s))


#: street-suffix word -> standard USPS abbreviation, applied token-by-token after
#: _norm_collapse so "BOULEVARD" and "BLVD" compare equal (2026-12-23 fault #3:
#: Burke id 345966's own independent address "1031 MALCOLM BOULEVARD" vs the
#: matched situs "1031 MALCOLM BLVD" is the same address and must agree).
_STREET_SUFFIX_ABBREV = {
    "STREET": "ST", "AVENUE": "AVE", "BOULEVARD": "BLVD", "DRIVE": "DR",
    "LANE": "LN", "ROAD": "RD", "COURT": "CT", "CIRCLE": "CIR", "PLACE": "PL",
    "TRAIL": "TRL", "TR": "TRL", "PARKWAY": "PKWY", "HIGHWAY": "HWY",
    "TERRACE": "TER", "SQUARE": "SQ", "EXTENSION": "EXT", "HEIGHTS": "HTS",
    "CROSSING": "XING", "JUNCTION": "JCT", "MOUNTAIN": "MTN",
    # directional prefixes/suffixes -- same USPS-standard, zero-ambiguity abbreviation
    # class as the street-suffix table above (found live on 3 of Burke's 13 parno/
    # altparno rows: "EAST UNION STREET" vs "E UNION ST", "NORTH GREEN STREET" vs
    # "N GREEN ST", "WEST UNION STREET" vs "W UNION ST" -- same street in all 3).
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
    # spelled-out ordinal -> numeral+suffix (2026-12-23 fault #5: Burke id 335349's
    # own independent address "201 2nd Street SW" vs matched "201 SECOND ST SW" is
    # the same street, "2nd"/"SECOND" is a numeral-vs-spelled-out mismatch, not a
    # street-suffix one -- same token-substitution mechanism, separate table so the
    # two abbreviation classes stay distinguishable in review).
    "FIRST": "1ST", "SECOND": "2ND", "THIRD": "3RD", "FOURTH": "4TH", "FIFTH": "5TH",
    "SIXTH": "6TH", "SEVENTH": "7TH", "EIGHTH": "8TH", "NINTH": "9TH", "TENTH": "10TH",
    "ELEVENTH": "11TH", "TWELFTH": "12TH", "THIRTEENTH": "13TH", "FOURTEENTH": "14TH",
    "FIFTEENTH": "15TH", "SIXTEENTH": "16TH", "SEVENTEENTH": "17TH",
    "EIGHTEENTH": "18TH", "NINETEENTH": "19TH", "TWENTIETH": "20TH",
}


def _norm_addr(s):
    """_norm_collapse() plus street-suffix abbreviation normalization -- use this,
    never _norm_collapse() directly, for any SITUS/address comparison."""
    collapsed = _norm_collapse(s)
    toks = collapsed.split()
    return " ".join(_STREET_SUFFIX_ABBREV.get(t, t) for t in toks)


_BENIGN_SUFFIX_TOKENS = ("HEIRS", "HEIR", "ESTATE", "LIFE ESTATE", "ET AL", "ETAL",
                          "ET UX", "TRUSTEE", "TRUST", "&", "AND")


def owner_agrees(independent_owner, matched_owner):
    """True if the two owner strings name the same person/entity: exact match,
    or a benign variant (added/removed HEIRS-style suffix or joint-owner
    token, one owner's tokens a subset of the other's)."""
    if not independent_owner or not matched_owner:
        return None  # nothing to compare
    a, b = _norm_collapse(independent_owner), _norm_collapse(matched_owner)
    if a == b:
        return True

    def strip(s):
        return " ".join(t for t in s.split() if t not in _BENIGN_SUFFIX_TOKENS)

    sa, sb = strip(a), strip(b)
    if sa == sb:
        return True
    ta, tb = set(sa.split()), set(sb.split())
    if ta and tb and (ta <= tb or tb <= ta):
        return True
    return False


def situs_agrees(independent_situs, matched_situs):
    """True if the matched situs (bare street) is the lead of the
    independent roll's situs (which may carry city/state/zip), after
    street-suffix abbreviation normalization (BOULEVARD/BLVD etc.)."""
    if not independent_situs or not matched_situs:
        return None  # nothing to compare
    nr, ng = _norm_addr(independent_situs), _norm_addr(matched_situs)
    if not ng:
        return None
    return nr.startswith(ng) or ng.startswith(nr)


#: Named primary-source (owner, address) extractors, keyed by board `source` string --
#: each reads ONLY that source's own named field(s) in its own raw block, never a
#: generic multi-block scan. Three faults this must never repeat (found 2026-12-23):
#:   1. raw["gis"] is parcel_cache's own OUTPUT (the same owner_mailing matching
#:      mechanism's prior-run result) -- comparing against it is circular, not
#:      independent evidence, and it must never be read here.
#:   2. a MAILING address is not a SITUS -- they legitimately differ for an absentee
#:      owner, so a source's own mailing field is never passed as the address half.
#:   3. street-suffix abbreviations must be normalized before comparing -- handled by
#:      situs_agrees()/_norm_addr() above, not here.
#: A source not listed returns (None, None): a safe no-op (nothing to compare), never
#: a guess at some other block.
_INDEPENDENT_FIELDS = {
    "counties_nc.burke_wildfire_tax": ("avalon_wildfire", "owner", "situs_raw"),
    "counties_nc.cleveland_wildfire_tax": ("avalon_wildfire", "owner", "situs_raw"),
    "counties_nc.nc_heir_estate_parcels": ("heir_estate", "owner_of_record", None),
    "counties_generic.state_contamination.nc_ust_incidents": ("state_contamination", "IncidentName", "Address"),
    "counties_generic.state_contamination.nc_inactive_hazardous": ("state_contamination", "SITENAME", "SITEADDR"),
    "counties_nc.nc_deq_dsca": ("nc_deq_dsca", "facility_name", None),
    "counties_generic.epa_frs.sems": ("epa_frs", "site_name", None),
    "counties_generic.epa_frs.acres": ("epa_frs", "site_name", None),
}


#: avalon_wildfire's situs_raw mixes real-estate street addresses with personal-
#: property (mobile home / vehicle) tax-tag strings sharing the SAME parcel number
#: on this county's system -- "1983 FLEETWOOD / 00014 00070", "1987 CHEV / CAMARO".
#: Confirmed live on Cleveland (71 of 1,610 avalon_wildfire situs_raw values in the
#: 2026-12-23 resolved set match this shape), root cause is in the scraper's own
#: per-parcel aggregation (avalon_burke_cleveland_tax.py's _records_to_listings:
#: "newest wins" can pick a personal-property bill's SitusAddress when it shares a
#: ParcelNumber with the real-estate bill and is the more recent record) -- a
#: separate, deeper finding reported to the coordinator, not fixed here. This is a
#: guard against trusting the SYMPTOM as address evidence, not a fix for the cause.
_STREET_SUFFIX_WORDS = frozenset(
    list(_STREET_SUFFIX_ABBREV.keys()) + list(_STREET_SUFFIX_ABBREV.values())
)
_YEAR_PREFIX = re.compile(r"^\s*(19|20)\d{2}\s")


def _looks_like_personal_property_tag(addr):
    """True for a situs_raw value shaped like a manufactured-home/vehicle tax tag
    (model-year prefix, no recognizable street-suffix word) rather than a street
    address."""
    if not addr or not _YEAR_PREFIX.match(addr):
        return False
    toks = _norm(addr).split()
    return not any(t in _STREET_SUFFIX_WORDS for t in toks)


def independent_fields_for(source, raw):
    """The row's own independent (owner, address) for `source`, read from a single
    named primary-source block/field pair -- see _INDEPENDENT_FIELDS. Returns
    (None, None) for an unmapped source (safe no-op, not a guess)."""
    spec = _INDEPENDENT_FIELDS.get(source)
    if not spec:
        return None, None
    block_key, owner_field, addr_field = spec
    block = (raw or {}).get(block_key) or {}
    owner = block.get(owner_field) if owner_field else None
    addr = block.get(addr_field) if addr_field else None
    if isinstance(addr, str) and not re.match(r"^\s*\d", addr.strip() or ""):
        addr = None  # a facility/park/highway name, not a house-numbered address
    elif isinstance(addr, str) and _looks_like_personal_property_tag(addr):
        # owner_field and addr_field for this source come from the SAME underlying
        # record (e.g. avalon_wildfire's per-parcel "newest" bill) -- if that record
        # is a personal-property tag, its owner is equally suspect (same compromised
        # record), not just its address, so discard both.
        addr = None
        owner = None
    return (owner or None), (addr or None)


def exact_parcel_trust_decision(independent_owner, independent_situs, matched_owner, matched_situs):
    """For an exact-parcel-id match with independent evidence on the row:
    trust it live if owner agrees, OR situs agrees, OR neither can be
    compared (no independent value on that axis). Withhold ("both_differ")
    only when BOTH axes have an independent value to compare AND BOTH
    disagree -- a record number can be reused/renumbered, so the id
    matching alone isn't enough once two independent signals both say no.
    Returns ("live", None) or ("withhold", "id matched, owner and situs both differ")."""
    o = owner_agrees(independent_owner, matched_owner)
    s = situs_agrees(independent_situs, matched_situs)
    if o is False and s is False:
        return "withhold", "id matched, owner and situs both differ"
    return "live", None


#: Replicates enrichment_owner_mailing.has_independent_identity()'s overall contract
#: (True if ANY raw block on the row has independent owner/address evidence) but
#: fixes the gis-block circularity fault: for any source whose raw block key is
#: covered by _INDEPENDENT_FIELDS above, evidence is read ONLY through
#: independent_fields_for() (named field, no gis, no mailing-as-situs). For every
#: OTHER block, falls back to the original generic scan -- same as before, except
#: "gis" itself is now always skipped (it is never independent evidence for ANY
#: source, mapped or not). This keeps the blast radius to exactly what changed:
#: sources already mapped get the precise check; nothing else regresses.
_GENERIC_PIPELINE_BLOCKS = {"owner_mailing", "owner_mailing_candidates", "owner_name_unverified",
                            "skip_trace", "outreach", "crm", "call_ready", "owner_phone", "owner_email",
                            "owner_cluster", "owner_name_as_of", "owner_name_source", "owner_of_record_differs",
                            "gis"}
_NAMED_BLOCK_KEYS = {spec[0] for spec in _INDEPENDENT_FIELDS.values()}


def has_independent_identity_fixed(raw, mapped_sources_present=None):
    """raw: the row's raw dict. mapped_sources_present: optional iterable of board
    `source` strings known to apply to raw blocks present on this row (if omitted,
    every _INDEPENDENT_FIELDS source is tried against whatever block key it names --
    safe either way since independent_fields_for() just returns (None, None) when
    the named block key isn't present)."""
    for src_key in (mapped_sources_present or _INDEPENDENT_FIELDS.keys()):
        owner, addr = independent_fields_for(src_key, raw)
        if owner or addr:
            return True
    for key, block in (raw or {}).items():
        if key in _GENERIC_PIPELINE_BLOCKS or key in _NAMED_BLOCK_KEYS or not isinstance(block, dict):
            continue
        for field_name, value in block.items():
            if not isinstance(value, str) or not value.strip():
                continue
            fn = field_name.lower()
            if "owner" in fn:
                return True
            if fn in ("address", "situs", "situs_raw", "full_address", "siteaddr", "mailing", "addr_line1") and re.match(r"^\s*\d", value.strip()):
                return True
    return False
