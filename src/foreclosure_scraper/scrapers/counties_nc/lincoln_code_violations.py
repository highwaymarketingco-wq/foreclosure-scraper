"""Lincoln County NC open code violations — an address-keyed distress source.

The county's TRACKiT "Code Violations Archive" layer (a free, anonymous ArcGIS
REST endpoint, no auth and no CAPTCHA) carries every code-enforcement case the
county has ever filed: the violation ID, the situs address, a location/parcel
reference, the violation type/description, the received date, the violator/owner
name, and — for a handful of rows — a phone/email.

An OPEN violation is a direct property-distress signal: the owner has been told
in writing to fix something and hasn't. Stacked on a tax, estate, or foreclosure
signal at the same property it is one of the strongest tells in the book.

Because it is situs-keyed it JOINS rather than duplicates — ``street_address``
puts every row on the same address the tax-foreclosure / heir / delinquent-tax
lead already carries, so an open violation merges onto the existing board lead
for that property instead of creating a second one, and stands alone as a net-new
lead where nothing else has hit yet.

Cases are grouped so one PROPERTY produces one listing carrying all of its open
violations, not one listing per complaint.

Status is written as a NOT-LIKE exclusion of closed/resolved/inactive/void
dispositions rather than an allowlist of open statuses, so a newly-added open
status shows up as a lead instead of silently vanishing.

Dateless (a violation has no sale date) -> routed via DATELESS_OK_SOURCES.
Gate with FORECLOSURE_LINCOLN_CODE=0.

TLS NOTE (found 2026-09-15, background triage agent, this codebase's
zero-row-scraper audit; confirmed live by hand before touching this
file): `arcgisserver.lincolncountync.gov` serves an INCOMPLETE
certificate chain -- the leaf cert itself is valid and current (not
expired, not self-signed, not a spoof), the county's server is just
missing the intermediate CA in what it presents, so httpx's default
`verify=True` fails with "unable to get local issuer certificate" while
a real browser (which caches/fetches intermediates itself) loads it
fine. Confirmed live: `verify=False` against this exact host returns a
normal 200 with real data (66 open violations at the time this was
found). This is a server misconfiguration on the county's own domain,
not a reason to distrust the endpoint -- fetches here use a LOCAL
httpx.AsyncClient with verify=False scoped to ONLY this one call, not a
change to the shared `http_client.client()` every other scraper uses.

LIVE RE-VERIFY 2026-10-13 (source-completeness audit, Pattern A -- ArcGIS
FeatureServer/MapServer attachments): the 2026-10-13 audit flagged this file
as never checking `hasAttachments`/`queryAttachments` on the TRACKiT "Code
Violations Archive" layer, the same gap class fixed on asheville_helene.py
and henderson_code_violations.py. Live-checked directly (verify=False, same
TLS note as above) against `.../TRACKiT/MapServer/8?f=json`:
`hasAttachments: false` in the layer's own metadata. A direct
`queryAttachments` call against real open-case objectids (3786, 3787) did
not return an attachment payload at all -- this older on-prem ArcGIS Server
(currentVersion 10.71) just serves the same layer-metadata document back for
that sub-path (not even routed as a distinct operation), consistent with the
metadata's own `hasAttachments: false` rather than contradicting it. No fix
applied; nothing to fetch.

2026-12-15 HOST MIGRATION -- CONFIRMED DEAD, NOT A RENAMED-URL FIX: part of
the Lincoln County host migration (see f18aa83b). arcgisserver.lincolncountync.gov
(the .gov host this file already used) 301-redirects to
`gis.lincolncountync.gov/arcgis/rest/services/...` -- but that `/arcgis/`
path prefix doesn't exist at all on the new host (a generic IIS 404 page,
not even ArcGIS-routed; confirmed live). The REAL current path structure on
the new host is `/server/rest/services/...` (confirmed working for every
other Lincoln NC module in this migration round). Under THAT correct path,
`TRACKiT/MapServer` exists (HTTP 499 "Token Required", not 404 -- a real,
consistently-reproduced auth wall, not a routing glitch) but is no longer
public: this specific case-management layer, unlike every tax/parcel layer
in this migration, now requires a token this project has no legitimate way
to obtain. Checked for a surviving public path to the same data before
concluding this: (1) every service/folder on the new host's services root,
including the `OpenGov` folder, which turned out to be county-
branding-adjacent -- `OpenGov/OpenGov/MapServer`'s own metadata literally
says "used for TRAKiT GIS map service" and tags itself "Lincoln
County,TRACKiT" -- but it is a 101-layer BASEMAP service (addresses,
parcels, zoning, roads, water, census) for the TRAKiT web app's map
background, not the case-record table; none of its layers carry
VIOLATIONID/VIOLATETYPE/STATUS/SUBMITDT or any violation-case field. (2)
The county's own Code-Enforcement webpage (lincolncountync.gov/369/Code-
Enforcement) only offers a "Submit a Complaint" form, no case lookup. (3) No
Lincoln County ArcGIS Hub/open-data site exists (checked hub.arcgis.com /
opendata.arcgis.com). This is a genuine, confirmed loss of public access to
this one dataset, not a gap in this migration's effort -- the URL below is
updated to the accurate (still-walled) new-host path for diagnostic honesty,
but fetch() short-circuits before calling it (see the inline note there) so
a real, otherwise-healthy run doesn't waste a network round-trip reaching a
host that will only ever answer 499.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from typing import Any, Iterable

import httpx
import structlog

from ... import arcgis_webmap as agw
from ...base_scraper import BaseScraper
from ...models import Listing, ListingType, PropertyKind

log = structlog.get_logger()

ENV_OFF = "FORECLOSURE_LINCOLN_CODE"

#: 2026-12-15: updated to the new host's accurate path for diagnostic honesty,
#: but this layer is now token-walled there (HTTP 499) -- see the module
#: docstring's 2026-12-15 note. fetch() short-circuits before calling this.
LAYER = ("https://gis.lincolncountync.gov/server/rest/services/"
         "TRACKiT/MapServer/8")

#: Human-readable source link — the county GIS map service the layer backs.
SOURCE_URL = ("https://gis.lincolncountync.gov/server/rest/services/"
              "TRACKiT/MapServer")

#: Set once fetch() confirms the host migration left this layer token-walled
#: (2026-12-15) -- see the module docstring. Short-circuits fetch() so a real
#: run doesn't waste a 45s-timeout-eligible call on a host that only answers
#: 499 "Token Required". Flip back to False if the county ever reopens it.
_CONFIRMED_WALLED = True

_FIELDS = ("OBJECTID", "VIOLATIONID", "FULLADDR", "LOCDESC", "VIOLATETYPE",
           "VIOLATEDESC", "CODE", "SUBMITDT", "NAME", "PHONE", "EMAIL", "STATUS")
_OUT_FIELDS = ",".join(_FIELDS)

#: Statuses that close/retire a case. Expressed as a NEGATIVE filter so a status
#: the county adds later defaults to OPEN (a new lead) rather than to invisible.
#: NULL-status rows drop out by SQL NULL semantics.
_CLOSED_LIKE = (
    "Closed%",
    "Resolved%",
    "Inactive%",
    "Void%",
    "%No Further Action%",
    "%Compl%",          # Complete / Completed / Compliance
    "Withdrawn%",
    "Dismiss%",
)
_OPEN_WHERE = " AND ".join(f"STATUS NOT LIKE '{p}'" for p in _CLOSED_LIKE)

#: Business/entity markers — when NAME matches one of these it is a contractor or
#: company, NOT the individual owner, so it is kept in raw but NOT promoted to
#: owner_name (which downstream treats as an outreachable individual).
_ENTITY_RE = re.compile(
    r"\b(llc|l\.l\.c|inc|incorporated|corp|corporation|co\.|company|"
    r"ltd|llp|l\.p|lp|builders?|construction|contractors?|properties|"
    r"property|holdings?|enterprises?|investments?|associates?|assoc|"
    r"group|services?|management|rentals?|realty|homes?|trust|bank|"
    r"church|ministries|hoa|partners?|development|dev\b)\b", re.I)

#: VIOLATETYPE is NULL on every row (live-verified 2026-10-02, all 3,465 rows) --
#: a promising-looking but dead field, same pattern seen elsewhere in this repo
#: (Greenville's RESGRADE, Buncombe tax-history's Exemption). VIOLATEDESC free
#: text is the only usable category signal. Live-sampled 2026-10-02 against the
#: 66 currently-open cases: the clear physical deterioration/dumping categories
#: (Solid waste, Junkyard, Junk vehicles, Abandoned structure) are the majority;
#: paperwork/cosmetic categories (Sign, Use violation, Setback encroachment,
#: Accessory/Addition - No permit, Commercial vehicles, Underpinning, RV used as
#: residence) do not indicate vacancy or structural distress -- same severe/
#: not-severe split henderson_code_violations._SEVERE already draws for its own
#: county, applied to Lincoln's own vocabulary rather than reused verbatim.
_SEVERE = re.compile(
    r"(solid\s*waste|junk\s*yard|junkyard|junk\s*vehicle|abandoned\s*structure)",
    re.I)

#: 2026-11-16 (vacant_structure "no source known" research pass): of the 66 open-case
#: live sample, only "Abandoned structure" (2 of 66) is itself vacant-STRUCTURE evidence
#: -- solid waste/junk vehicles/junkyard are nuisance-complaint categories on an otherwise-
#: occupied property and were never meant to feed the separate vacancy/vacant columns
#: (they stay in _SEVERE above for the code_enforcement/distressed signals only). This
#: scraper has never written raw["vacancy"]/raw["gis"]["vacant"] at all -- the same
#: raw-key-naming gap already fixed for gastonia_code_enforcement.py/kinston_proposed_
#: demolition.py/rocky_mount_blight_survey.py (see each file's own history), just never
#: swept for this one. Small (2 live rows), but real, free, and genuinely net-new for a
#: column gap_matrix.py's own Spec calls "a rare open-data product".
_VACANT = re.compile(r"abandoned\s*structure", re.I)

_PAGE = 1000


def _clean(v: Any) -> str | None:
    if v in (None, "", " "):
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    return s or None


def _epoch_to_dt(v: Any) -> datetime | None:
    """ArcGIS dates are epoch milliseconds (UTC)."""
    if v in (None, "", " "):
        return None
    try:
        return datetime.fromtimestamp(float(v) / 1000.0, tz=timezone.utc).replace(tzinfo=None)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _iso(v: Any) -> str | None:
    dt = _epoch_to_dt(v)
    return dt.date().isoformat() if dt else None


def _is_person(name: str | None) -> bool:
    """A person-owner name (kept for owner_name) vs a contractor/company (raw only)."""
    if not name:
        return False
    return not _ENTITY_RE.search(name)


def _group_key(attrs: dict) -> str | None:
    """One listing per PROPERTY: the situs address (upper-cased, whitespace-normalized)."""
    addr = _clean(attrs.get("FULLADDR"))
    if addr:
        return addr.upper()
    # No address — fall back to the location/parcel reference so nothing is lost.
    loc = _clean(attrs.get("LOCDESC"))
    return f"LOC:{loc}" if loc else None


def build_listing(feats: list[dict], now: datetime | None = None) -> Listing | None:
    """Fold every open case at one property into a single Listing."""
    now = now or datetime.utcnow()
    if not feats:
        return None

    # Newest case first — it drives the headline fields.
    feats = sorted(feats, key=lambda f: ((f.get("attributes") or {}).get("SUBMITDT") or 0),
                   reverse=True)
    attrs = [(f.get("attributes") or {}) for f in feats]
    head = attrs[0]

    def _first(field: str) -> str | None:
        """Newest non-blank value across the group — a later case can be filed
        with a blank owner/address that an earlier one at the same property has."""
        for a in attrs:
            v = _clean(a.get(field))
            if v:
                return v
        return None

    address = _first("FULLADDR")
    name_raw = _first("NAME")
    loc = _first("LOCDESC")
    if not address and not loc:
        return None

    owner = name_raw if _is_person(name_raw) else None

    lat = lng = None
    for f in feats:
        g = f.get("geometry") or {}
        if g.get("y") is not None and g.get("x") is not None:
            lat, lng = float(g["y"]), float(g["x"])
            break

    violations = [{
        "violation_id": _clean(a.get("VIOLATIONID")),
        "type": _clean(a.get("VIOLATETYPE")),
        "description": _clean(a.get("VIOLATEDESC")),
        "code": _clean(a.get("CODE")),
        "status": _clean(a.get("STATUS")),
        "date": _iso(a.get("SUBMITDT")),
    } for a in attrs]

    # description = the code-enforcement distress note (type + free-text desc).
    notes = []
    for v in violations:
        part = v["type"] or ""
        if v["description"]:
            part = f"{part}: {v['description']}" if part else v["description"]
        if part:
            notes.append(part)
    seen: set[str] = set()
    notes = [n for n in notes if not (n.lower() in seen or seen.add(n.lower()))]
    headline = notes[0] if notes else "code violation"
    opened = _epoch_to_dt(head.get("SUBMITDT"))
    desc = (f"Open code violation ({headline}) in Lincoln County, NC"
            + (f" — owner {owner}" if owner
               else (f" — party {name_raw}" if name_raw else ""))
            + (f"; {len(violations)} open cases at this property" if len(violations) > 1 else ""))

    # Phone/email are county-published, NOT owner-consented — DNC/TCPA gated so
    # the outreach layer scrubs before anything is dialed (same shape as the
    # county_published enrichers use).
    contacts: list[dict[str, Any]] = []
    for a in attrs:
        ph = _clean(a.get("PHONE"))
        em = _clean(a.get("EMAIL"))
        if ph or em:
            contacts.append({
                "phone": ph,
                "email": em,
                "source": LincolnCodeViolations.slug,
                "county_published": True,
                "consent": "none",
                "needs_dnc_scrub": True,
            })

    # 2026-10-02 breadth fix: this scraper has NEVER written raw['code_enforcement']
    # (only its own 'lincoln_code' key) since it was built -- so every one of its
    # real, live, open-case leads (63 properties / 66 cases as of the original
    # 2026-09-15 build) was invisible to distress_score.py's code_enforcement
    # PROPERTY signal and to the county-signal coverage tracker, which both read
    # raw['code_enforcement'] specifically. Same raw-key naming gap as the
    # arcgis_distress_layers.py bridge added the same day. `severe` reuses the
    # Henderson precedent: an open case is still shown either way (has_open stays
    # True), it just only earns PROPERTY credit when the category is one of the
    # VIOLATEDESC-matched physical-deterioration/dumping types, not a paperwork/
    # cosmetic one (Sign, Use violation, Setback encroachment, ...).
    types = sorted({v["description"] for v in violations if v["description"]})
    severe = any(_SEVERE.search(t) for t in types)
    vacant = any(_VACANT.search(t) for t in types)

    raw: dict[str, Any] = {
        "lincoln_code": {
            "county": "Lincoln",
            "open_violations": len(violations),
            "violations": violations[:12],
            "violation_id": _clean(head.get("VIOLATIONID")),
            "status": _clean(head.get("STATUS")),
            "code": _clean(head.get("CODE")),
            "locdesc": loc,
            "name_raw": name_raw,
            "has_open": True,
            "opened": opened.date().isoformat() if opened else None,
            "source": "lincoln_county_code_violations_archive",
        },
        "code_enforcement": {
            "county": "Lincoln",
            "open_violations": len(violations),
            "total_violations": len(violations),
            "prior_cases": 0,
            "repeat_offender": len(violations) >= 2,
            "violation_types": types,
            "severe": severe,
            "violations": [{
                "violation": v["description"] or v["type"] or "unknown",
                "status": v["status"] or "unknown",
                "date": v["date"],
                "case_id": v["violation_id"],
            } for v in violations[:8]],
            "has_open": True,
            "vacancy_adjacent": severe,
            "opened": opened.date().isoformat() if opened else None,
            "source": "lincoln_county_code_violations_archive",
        },
    }
    if contacts:
        raw["lincoln_code"]["contacts"] = contacts
    if severe:
        raw["distressed"] = True
    if vacant:
        raw["vacancy"] = {"vacant": True, "basis": "abandoned_structure",
                          "source": "lincoln_county_code_violations_archive"}
        # Mirror into raw["gis"]["vacant"], the key gap_matrix.py's "vacant" column
        # actually checks (separate from "vacancy" above) -- same dual-write shape
        # kinston_proposed_demolition.py's utility_cutoff branch and charlotte_open_
        # data.py's fof_ordered branch already use for the identical pair of keys.
        raw.setdefault("gis", {})["vacant"] = True

    return Listing(
        source=LincolnCodeViolations.slug,
        source_url=SOURCE_URL,
        listing_type=ListingType.UNKNOWN,
        property_kind=PropertyKind.UNKNOWN,
        state="NC",
        county="Lincoln",
        street_address=address,
        defendant=owner,
        owner_name=owner,
        sale_date=None,
        latitude=lat,
        longitude=lng,
        case_number=_clean(head.get("VIOLATIONID")),
        description=desc,
        first_seen=now,
        last_seen=now,
        raw=raw,
    )


class LincolnCodeViolations(BaseScraper):
    slug = "counties_nc.lincoln_code_violations"
    name = "Lincoln County NC Open Code Violations (address-keyed)"
    category = "motivated_seller"
    expected_min_count = 0
    timeout_s = 180.0
    requires_apify = False
    optional = True

    async def fetch(self) -> Iterable[Listing]:
        if os.environ.get(ENV_OFF, "1") == "0":
            log.info("lincoln_code.disabled")
            return []
        if _CONFIRMED_WALLED:
            # 2026-12-15 host migration: this layer is now token-walled on
            # the new host (HTTP 499, confirmed live, not a routing glitch;
            # see the module docstring's 2026-12-15 note) and the old host's
            # redirect target is itself a dead path. Short-circuit rather
            # than spend a real network round-trip on a call that can only
            # ever fail -- a loud, explained zero instead of a silent one
            # behind the bare `except Exception: break` below.
            log.info("lincoln_code.source_walled",
                      reason="TRACKiT/MapServer token-required since the "
                             "2026-12 host migration; no public replacement found")
            return []
        # verify=False: see the module docstring's TLS note. Scoped to this one
        # host's known-broken (incomplete, not malicious) cert chain.
        async with httpx.AsyncClient(timeout=45.0, verify=False) as http:
            feats = await agw.query_features(
                http, LAYER, where=_OPEN_WHERE, out_fields=_OUT_FIELDS,
                return_geometry=True, out_sr=4326, order_by="OBJECTID ASC",
                page=_PAGE, max_records=20000)

        groups: dict[str, list[dict]] = {}
        for ft in feats:
            key = _group_key(ft.get("attributes") or {})
            if key:
                groups.setdefault(key, []).append(ft)

        now = datetime.utcnow()
        out: list[Listing] = []
        for feat_group in groups.values():
            li = build_listing(feat_group, now=now)
            if li:
                out.append(li)
        log.info("lincoln_code.parsed", open_cases=len(feats), properties=len(groups),
                 listings=len(out))
        return out


if __name__ == "__main__":
    import asyncio

    async def _main() -> None:
        s = LincolnCodeViolations()
        rows = await s.safe_run()
        print(f"outcome={s.last_outcome} count={len(rows)}")
        for li in rows[:15]:
            lc = li.raw["lincoln_code"]
            print(f"  {(li.owner_name or lc['name_raw'] or '')[:26]:26} "
                  f"open={lc['open_violations']} {(li.street_address or '')[:28]:28} "
                  f"{(li.description or '')[:40]}")

    asyncio.run(_main())
