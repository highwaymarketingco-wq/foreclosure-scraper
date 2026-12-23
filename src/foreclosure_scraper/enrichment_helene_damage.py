"""Hurricane Helene structural-damage enrichment (TIME-SENSITIVE).

Stamps ``raw['storm_damage'] = {damage_level, estimated_loss, occupancy,
source, ...}`` on any lead whose parcel_id or street address matches a
public county/FEMA post-Helene damage-assessment layer. A destroyed /
major-damage structure on a distressed parcel is one of the strongest
motivated-seller signals we can attach, but these public layers are being
actively curated and will decay — pull them while they're live.

Compliant sources only (open ArcGIS REST FeatureServers, no auth / no
CAPTCHA / no ToS-scrape wall). Live-verified 2026-07-02:

  * Spartanburg SC — Property_Damage_Assessments/25 (1531, Palmetto+Red Cross)
    and Palmetto_Property_Damage/2 (696). Both carry Parcel_ID + full Address +
    Building_Damage + Estimated_Loss; Palmetto also carries Occupancy_type.
  * Buncombe NC — NC_BuncombeCnty_PPDR_Dashboard_Helene_RT2024/0 (1461). A
    Private-Property-Debris-Removal parcel join: pin + Address + the
    residential/commercial flag + service requested + ROE status.
  * Buncombe NC — HeleneCombinedDamageAssessmentResults_Clipped/0 (10,973;
    10,532 pin-keyed). THE AUTHORITATIVE PLACARD SOURCE: the countywide
    combined ATC-45 posting roll — red 1,542 / yellow 5,728 / green 3,693,
    plus a substantial_damage_determination (734 "yes") that is the FEMA
    50%-rule trigger, use/entry restrictions, and detailed-eval flags. Keyed
    on pinnum + structure_address. Live-verified 2026-08-03.
  * Buncombe NC — Accela/MapServer/7 (10,723 rows; 7,643 with a pin). The
    permit-system view of the same event: DamageType = DESTROYED (758 w/ pin)
    / MAJOR DAMAGE / INUNDATED / LANDSLIDE / MINOR DAMAGE-AFFECTED. Parcel
    join only (no address column). objectIdField is null on this layer, so
    pagination REQUIRES orderByFields (see ``order_by`` below) — without it
    the service 400s on any resultOffset request.

The two Buncombe layers ADD to (never replace) the PPDR layer: measured
against the live board, repointing off PPDR onto the placards would have
dropped 76 already-matched leads while gaining 306, so all three run and the
worst-damage-wins collision rule picks the strongest signal per parcel.

PRIVACY: the placard layer also carries ``building_contact_info`` (owner /
occupant phone + email). That column is deliberately NOT requested — the
outFields list is enumerated explicitly and never ``*``.

Each source is a single ArcGIS FeatureServer layer we page through ONCE into
memory (a few thousand rows), build parcel + address indexes, then match each
listing locally. Two shared-host services -> a couple of paginated GETs total,
so this is cheap and polite (the http_client per-host throttle still applies).

Rutherford / McDowell / Polk: their live Helene layers (the statewide SARCOP
"Helen Work Map" InundatedBuildings layers + the county recovery dashboards)
are FLOOD-INUNDATION footprints — "parcels with flooding" polygons keyed by an
address-number, with HAZUS coded building attributes but NO per-structure
damage rating and NO estimated-loss field. That is a different (weaker) signal
than the structural damage-assessment schema this enricher stamps, so those
counties are intentionally NOT wired here; a flood-footprint enricher is a
separate future build (slips to GATHER).

ROUND 15 SOURCE-RESEARCH UPDATE (2026-11-17) — gap_matrix storm_damage "no
source known" bucket, re-derived fresh: still exactly 58 cells / 236,152
est_rows_affected (unchanged from rounds 8/10/12). Rounds 10+12 had already
individually source-checked the top 25 by est_rows (NC Clay/Graham/Lee/
Yadkin/Stanly/Surry/Cherokee + York/Lexington/Transylvania/Rutherford/
Catawba/Pickens/Greenville/Rowan/Orangeburg/Oconee/Laurens/McDowell/
Cherokee-SC/Anderson/Polk/Iredell/Richland/Barnwell SC) — ~33 smaller cells
were left genuinely unchecked. This round individually web-searched the next
15 by est_rows among that unchecked tail: NC Nash (2,092), SC Kershaw (2,064),
SC Beaufort (2,044), NC Burke (2,030), NC Madison (1,705), SC Jasper (1,669),
NC Cleveland (1,607), SC Union (1,496), SC Greenwood (1,303), SC Newberry
(1,252), NC Haywood (1,249), SC Edgefield (1,076), NC Caldwell (1,054), NC
Jackson (969), NC Wilkes (930). Same result as every prior round's pass:
ZERO county-published parcel/structure-level damage-severity GIS layer found
for any of the 15 — only generic state tools (SCEMD damage-assessment app,
SC Nat'l Guard Survey123 crowdsourced points, never republished as open
data), county self-report web FORMS (Beaufort SC's assessor intake form,
Kershaw's Oct-2024 citizen survey, Greenwood's storm-recovery email) that
collect reports but publish no dataset back out, NOAA/FEMA narrative
severity figures (real damage, not a layer), and two specific dead-end leads
checked and ruled out live: (1) a "Hurricane_Helene_Overview_WFL1"
FeatureServer surfaced for Union SC turned out to be a storm-track/wind-swath
polygon ("the direction of Hurricane Helene, the counties...affected by
hurricane-force winds") — same wrong-shape category as the Rutherford/
McDowell/Polk SARCOP layer above, not a damage-severity dataset; (2) a
gis.equatorstudios.com "Madison County GIS Data" portal surfaced for Madison
NC is a generic commercial parcels/contours/LiDAR product page, not a damage
layer — same category as the recurring ReportAll commercial-parcel-vendor
dead end every prior round also ran into. All 15 stay "no source known,"
correctly: severity is real (every one of these 15 sits well inside round
8's own stated FEMA per-household severity range for the 58-cell bucket,
$1,130-$10,340/home, both well above the $810 false-positive decline
ceiling) and no county-published source exists to point a scraper at — per
this column's own established taxonomy (rounds 8/10/12), "confirmed real +
confirmed no source" stays OPEN, it is not grounds for a declined_registry
entry. No declined_registry change this round. ~18 of the original ~33
unchecked cells remain untouched for a future pass: SC Bamberg, NC Watauga,
SC Abbeville, SC Aiken, NC Ashe, SC Allendale, NC Mitchell, NC Alleghany, SC
Saluda, NC Macon, SC McCormick, NC Yancey, NC Avery, SC Chester, NC
Alexander, SC Hampton, SC Fairfield, NC Swain (all under ~690 est_rows each).

HENDERSON NC CORRECTION (2026-12-02) — gap_matrix flagged Henderson NC as
"built-but-low-yield" (~3,990 board rows, ~0 matched) and scoped it as a
PIN<->REID crosswalk problem: damage layer keyed on the county's PIN, board's
parcel_id on its REID. Investigated live. Both halves of that premise are
wrong, and so is the fix it implies:

  (1) The "henderson_damage_2024" source below (apTfC6SUmnNfnxuF /
      HC_DamageAssessments2024_PublicView/24) was NEVER Henderson County, NC.
      Its own AGOL item description says "Created for: Hillsborough County"
      and cites Florida's Public Record Law; every sampled row's geometry
      lands at ~27.9-28.0N/-82.1-82.6W, which is the Tampa Bay area, not
      Hendersonville NC (~35.3N/-82.45W). "HC" is Hillsborough County, FL, not
      Henderson County — collided on the abbreviation, and "HC_
      DamageAssessments2024_PublicView" / the ESF3_TYPDAMAGE coded-value
      domain is a generic FEMA ESF-3 template name many jurisdictions deploy
      verbatim, so the title match alone was never good evidence. (Even the
      old unit-test fixture for this source was, unknowingly, a verbatim copy
      of a real Hillsborough FL row.) The ~0 match rate was never a key-format
      mismatch: there is no Henderson NC row in this dataset to match, under
      any key scheme. The source has been removed rather than "fixed," since
      no crosswalk repairs a layer that is simply the wrong state's data.
  (2) The live board's Henderson NC parcel_id (sampled across every
      contributing source — nc_ptscloud_delinquent_tax, liensnc,
      nc_heir_estate_parcels, henderson_code_violations,
      nc_ecourts_lis_pendens, hendersonville_flood_zone_structures,
      nc_ust_incidents, nc_dam_safety) is already a bare 10-digit PIN (e.g.
      "9595172885", "0603526044") — the same shape as the county's own PIN
      field, confirmed live against gisweb.hendersoncountync.gov/arcgis/rest/
      services/Parcels/FeatureServer/0 (PIN "0506010728" vs REID "10006489" —
      REID is the shorter, differently-scoped field). There is no PIN/REID
      mismatch to cross over on the board side either.
  (3) A real replacement was searched for and not found. Henderson County's
      own ArcGIS Server (gisweb.hendersoncountync.gov) was enumerated folder
      by folder — root, Geoprocessing, GISWeb, Permitting, Planning, Tax,
      Utilities — and carries Parcels/Addresses/Roads/Flood_Data/
      Landslide_Data/imagery/LIDAR/Subdivisions/Districts, nothing
      damage-or-severity-shaped. The county's AGOL org has zero items
      matching "damage". General AGOL search for "Henderson County NC Helene
      damage assessment" / "... structural damage" surfaces only
      orthoimagery, a road-assessment layer, and a StoryMap — no
      parcel/structure-level severity dataset. Henderson NC joins the file's
      existing 58-county "no source known" bucket; it should move there in
      gap_matrix rather than stay "built-but-low-yield".
  (4) If a genuine Henderson NC damage layer ever surfaces, the join source
      to reach for is gisweb.hendersoncountync.gov's own Parcels/
      FeatureServer/0: it carries PIN + REID + LOCATION_ADDR +
      Centroid_Latitude/Centroid_Longitude on the same row, live-verified
      2026-12-02, so it can crosswalk PIN<->REID directly or support a
      lat/lng join against the board's own coordinates (99.8% of Henderson
      NC board rows — 3,981 of 3,990 — carry both), without needing to touch
      this enricher's matching code at all.

ROUND 16 — STATE/FEDERAL ANGLE RULED OUT (2026-12-02) — a research report proposed
trying national/state-level damage sources instead of per-county GIS hunting, to
cover the 18-county unchecked tail (Bamberg/Watauga/Abbeville/Aiken/Ashe/
Allendale/Mitchell/Alleghany/Saluda/Macon/McCormick/Yancey/Avery/Chester/
Alexander/Hampton/Fairfield/Swain) in one shot, or even surface parcel-level data
the county-GIS research missed for the 40 already-checked cells. All three
candidates were live-verified (curl/httpx only) and NONE pan out — each fails for
a different structural reason, not a coverage gap:

  * NWS Damage Assessment Toolkit (DAT) — REAL, no auth. Root:
    services.dat.noaa.gov/arcgis/rest/services/nws_damageassessmenttoolkit/
    DamageViewer/FeatureServer, layer 0 "Damage Points SDE" (242,063 rows
    all-time, nationwide). But its schema (stormdate, efscale, windspeed,
    damage_txt, dod_txt, lat/lon — NO parcel_id, NO address) confirms it is an
    Enhanced-Fujita WIND-SURVEY point tool (the "damage indicator" method NWS
    field teams use to estimate wind speed from trees/poles/outbuildings), not a
    comprehensive post-hurricane structural-damage canvas — the same wrong-shape
    category this file already ruled out for the Rutherford/McDowell/Polk
    flood-footprint and the Union SC tornado-swath dead ends above. Queried live
    for the Helene window (2024-09-24..10-10) across a generous NC+SC bounding
    box: 473 points total, 85% (404) are tree-damage indicators, only 17 are
    residential-structure indicators (FR12 / manufactured-home) in the whole
    two-state area, and 8 of those 17 sit in central Georgia (FFC office), not
    SC. The remainder is 0-1 isolated points per county at most (one "Roaring
    River" tornado point in Wilkes NC — already in the 40-checked bucket — and
    a few single CAE-office points near the Saluda/Abbeville/McCormick/
    Edgefield area). Zero of the 18 unchecked counties get anything resembling
    a usable dataset; this is noise, not a source.
  * OpenFEMA v2 (fema.gov/api/open/v2/IndividualsAndHouseholdsProgramValid
    Registrations and the sibling IHP/IA datasets) — REAL, no auth, and
    substantial (282,707 live-confirmed rows for NC's DR-4827 alone; SC's
    DR-4829 is comparably large). Individual-applicant rows carry genuinely
    rich severity fields (homeDamage, destroyed, roofDamage/Amount,
    foundationDamage/Amount, floodDamage/Amount, rpfvl/ppfvl FEMA-verified-loss
    dollars, habitabilityRepairsRequired) — but the live schema (checked against
    an actual returned row, every key enumerated) has NO street address, NO
    parcel ID, and NO lat/lon; only damagedZipCode + damagedCity + county + fips.
    This is deliberate (Privacy Act / Stafford Act redaction on individual
    disaster-assistance records), not a coverage limitation, and it holds for
    every dataset in this OpenFEMA family — there is no address-resolving field
    to add on a future recheck. Fails on "parcel/structure-level" by
    construction, same disqualifying shape as a zip/city aggregate even though
    the underlying rows are individual-level.
  * NC Helene Hub (nc-helene-data-nu.hub.arcgis.com) — REAL, no auth (confirmed
    live: distinct page title "North Carolina Helene Data" + a working DCAT
    feed listing 22 items, vs. four other guessed hub subdomains that all fall
    back to the generic empty "ArcGIS Hub" shell). Run by an "ABLE_NU" /
    org KUeKSLlMUcWvuPRM account (reads as a university-affiliated recovery-data
    site, not a core NCEM/state-government brand, though it covers NC Helene
    counties broadly). Its "Damage Assessment" catalog item is a static page
    with zero embedded FeatureServer/MapServer references (checked the raw
    HTML); its "Hurricane Helene Damage Assessment" item is a Survey123
    self-report FEEDBACK FORM — the same collects-reports-publishes-nothing
    shape already ruled out for Beaufort SC / Kershaw SC / Greenwood SC. The
    only REAL FeatureServer layers anywhere on the site are
    intersect_HAND_with_Helene_Counties_version2_WFL1 (NC_County boundaries +
    HAND_County_Joined_merged) — HAND = Height Above Nearest Drainage, a
    flood-risk model joined to county polygons, i.e. the identical
    flood-inundation-footprint wrong shape (HAZUS-coded, no per-structure
    damage rating, no estimated-loss field) already documented above for
    Rutherford/McDowell/Polk. Everything else on the site (water quality, well
    water, health-department contacts, recovery dashboards) is unrelated to
    structural damage. No usable layer exists here at any grain.

Net result: the storm_damage 18-county unchecked tail and the 40-county
checked-dead-end bucket are BOTH UNCHANGED by this round — "no source known"
was already the correct gap_matrix classification for all of them and stays
correct; this was a negative result on the state/federal ANGLE itself, not a
per-county determination, so no declined_registry entry was added (nothing here
overrides an incorrect "sourced-not-built"/"walled" heuristic — the existing
"no source known" classification already matches reality). No code change to
SOURCES; the 18-county tail is still open for a future round that finds a real
per-county or per-region GIS layer.

ROUND 17 (2026-12-15) — the 18-county tail, finally individually checked (9 NC
+ 9 SC, parallel research, same bar as every round above). 2 real finds:

  * Ashe NC — HeleneAshe/FeatureServer/2 "Structure Tracking" (111 rows,
    address-keyed, no parcel field). Every row carries USER_County='Ashe' /
    USER_State='NC' explicitly — no Henderson/Hillsborough-style name-collision
    risk, and this enricher cross-checks those fields per row anyway rather than
    trust the service name alone. FEMA damage-percentage brackets
    (USER_Initial_damage__descripton: "1-10%"/"10-30%"/"30-70%"/"70-100%"/
    "NONE") — a different taxonomy from every other source's word scale, so
    slotted into _DAMAGE_RANK by FEMA's own convention rather than translated
    through a lossy word mapping. Also carries the FEMA substantial-damage
    yes/no determination (same 50%-rule marker as Buncombe's placard layer) and
    a genuine numeric repair-cost field (USER_Cost_to_repair__source_, live-
    checked as clean digit strings) — deliberately NOT the market-value field
    on the same layer, a different concept. Small (111 vs. ~790 est_rows) but
    real.
  * Avery NC — Avery_Imagery_Inspections/FeatureServer/12
    "Helene_Parcels_Damage" (317 rows). Full county tax-parcel/CAMA schema
    (PIN, PARNUM, OWNER_NAME, ADDRESS, LAND_VALU/BUILD_VALU/TOTAL_VALU, deed
    book/page) joined with a genuine damage field (waypoint: "destroyed" /
    "major" — both already in _DAMAGE_RANK from the word-based sources, no new
    entries needed). CITY is the owner's mailing address (Avery is a
    vacation-home county — Miami/Boca Raton owners are real, not a sign of a
    wrong-county join); PIN/PARNUM format and service name both confirm Avery,
    not a collision.

Both independently live-verified (schema + sample rows + row counts) before
being wired in, not just taken on the research pass's word.

The other 16 of the 18 stay "no source known", correctly — confirmed dead, not
disproven relevance, same taxonomy as the 40-county bucket:
  * SC (all 9: Abbeville/Aiken/Allendale/Bamberg/Chester/Fairfield/Hampton/
    McCormick/Saluda) — Abbeville/Allendale/Bamberg/Fairfield run qPublic with
    no ArcGIS REST API at all to query; Aiken's only Helene-adjacent AGOL item
    is a single raw aerial-imagery tile (one city park); Chester's
    "Affected_Parcels" is a boundary/acreage-change tracker for assessor
    re-platting (DEED_ACR_1/total_acre/prior_acre/new_acre/change), not
    damage, and its survey123 item is a generic all-hazards incident-command
    template (weapon/unified_command_structure fields), not a property survey;
    Hampton's AGOL hits are NRCS soil-classification layers; Saluda has only
    pre-2024 orthoimagery (no 2024/post-Helene imagery even, let alone a
    dataset); McCormick runs the same WTH GIS ("tgis") platform
    sc_wthgis_heir_estate.py already integrates — pure CAMA schema, no damage
    field exists on it. SCEMD's own statewide damage-assessment tool is the
    same Survey123 crowdsourced shape already ruled out for the SC National
    Guard's tool — collects reports, never republished as open data; SCOR's
    CDBG-DR materials are county-level housing-unit counts, the same
    redaction-shaped dead end as OpenFEMA's IHP records in round 16, not
    parcel/address-level.
  * NC (7 of 9: Alexander/Alleghany/Macon/Mitchell/Swain/Watauga/Yancey) —
    Alexander's only lead is well-water/demographic data plus an unrelated
    Hurricane-Francine church form and a person's name ("Whitney Alexanders"),
    not this county; Alleghany has only NCDOT orthoimagery and a debris-removal
    self-report form; Macon's 30-layer "Macon_WFL1" dashboard (same org as
    round 16's NC Helene Hub) has real flood/HAND layers but its base parcels
    layer carries zero damage/severity field, checked directly; Mitchell's top
    AGOL hit is Mitchell Shire, Victoria, AUSTRALIA — a pure name collision,
    not this county; Swain has nothing in ArcGIS Online under any search
    variant; Watauga's "Helene Response" map is road-closure/incident tracking
    with no address or damage field; Yancey's several "Flood Damage Assessment"
    maps (Cane River/South Toe River/Jacks Creek, all by the same author) share
    one template — flood-zone overlay + a commercial parcel layer with zero
    damage fields (checked directly) + debris-removal photos.

One side lead worth naming for a future round, not chased here since it's out
of scope (not Helene-affected, not in this bucket): Charleston County SC runs
a named commercial damage-assessment product, "CrisisTrack"
(gisccapps.charlestoncounty.org/.../EMD/CrisisTrack/MapServer) — a real vendor
name not seen in any prior round. Worth checking whether any OTHER SC county
runs the same product on a future pass; a shared vendor name is a more
promising lead than another round of generic web search.
"""
from __future__ import annotations

import os
from typing import Any, Optional

import httpx
import structlog

from . import arcgis_webmap as agw
from .http_client import client
from .layer_guard import LayerHarvest
from .models import Listing, _normalize_addr, _normalize_parcel, addr_has_house_number

log = structlog.get_logger()

ENV_OFF = "FORECLOSURE_HELENE_DAMAGE_OFF"

#: Per-layer row ceiling. The biggest live layer (Buncombe's ATC-45 placard
#: roll) is ~11k, so this is headroom, not a filter — hitting it means the
#: layer grew past what we believe it is and the join index would be
#: silently short.
_MAX_ROWS_PER_LAYER = 60000

# ---- Source registry -------------------------------------------------------
#
# Each entry is one ArcGIS FeatureServer layer + a field map onto the common
# storm_damage schema. ``join`` says which keys we can match on for that layer
# ("parcel", "address", or both). Field names are the LIVE attribute names
# verified against each layer's ?f=json schema on 2026-07-02.

SOURCES: list[dict[str, Any]] = [
    {
        "key": "spartanburg_palmetto",
        "label": "Spartanburg County Palmetto Property Damage (Helene 2024)",
        "url": (
            "https://services6.arcgis.com/YJV3IFNXuNHJDIvn/ArcGIS/rest/services/"
            "Palmetto_Property_Damage/FeatureServer/2/query"
        ),
        "parcel_field": "Parcel_ID",
        "addr_field": "Address",
        "damage_field": "Building_Damage",
        "loss_field": "Estimated_Loss",
        "occupancy_field": "Occupancy_type",
        "structure_field": "Structure_Type",
        "zip_field": "Zip_Code",
        "join": ("parcel", "address"),
        "county": "Spartanburg",
        "state": "SC",
    },
    {
        "key": "spartanburg_assessments",
        "label": "Spartanburg County Property Damage Assessments (Palmetto + Red Cross, Helene 2024)",
        "url": (
            "https://services6.arcgis.com/YJV3IFNXuNHJDIvn/ArcGIS/rest/services/"
            "Property_Damage_Assessments/FeatureServer/25/query"
        ),
        "parcel_field": "Parcel_ID",
        "addr_field": "Address",
        "damage_field": "Building_Damage",
        "loss_field": "Estimated_Loss",
        "occupancy_field": None,          # not on this layer
        "structure_field": "Structure_Type",
        "zip_field": "Zip_Code",
        "join": ("parcel", "address"),
        "county": "Spartanburg",
        "state": "SC",
    },
    {
        "key": "buncombe_ppdr",
        "label": "Buncombe County PPDR Helene Right-of-Entry Parcels",
        "url": (
            "https://services.arcgis.com/HdtZMT2FmI4wPzTM/arcgis/rest/services/"
            "NC_BuncombeCnty_PPDR_Dashboard_Helene_RT2024/FeatureServer/0/query"
        ),
        "parcel_field": "pin",
        "addr_field": "Address",
        # No single damage-severity column; the presence of a debris/demo PPDR
        # request IS the damage signal. We derive a level from the requested
        # service + residential flag in _derive_buncombe_level().
        "damage_field": None,
        "loss_field": None,
        "occupancy_field": "Was_this_Property_Residential_o",
        "structure_field": "Was_this_Property_Residential_o",
        "zip_field": "Zipcode",
        # "Address" on this layer is what the applicant typed: 26 of the 134 records on the
        # board (2026-12-23) show a PO box. It is never a situs, so there is no address join
        # and the value is stored as applicant_address, not matched_address.
        "addr_is_applicant": True,
        "join": ("parcel",),
        "county": "Buncombe",
        "state": "NC",
        "where": "pin IS NOT NULL",
        "extra_fields": ("What_Service_are_you_Requesting", "Status",
                         "Was_this_Property_Residential_o"),
    },
    {
        "key": "buncombe_placards",
        "label": "Buncombe County Combined Helene Damage Assessment (ATC-45 placards)",
        "url": (
            "https://services6.arcgis.com/VLA0ImJ33zhtGEaP/arcgis/rest/services/"
            "HeleneCombinedDamageAssessmentResults_Clipped/FeatureServer/0/query"
        ),
        "parcel_field": "pinnum",
        "addr_field": "structure_address",
        # red / yellow / green ATC-45 posting, ranked in _DAMAGE_RANK below.
        "damage_field": "posting",
        "loss_field": None,               # no dollar loss on this layer
        "occupancy_field": "primary_occupancy_type",
        "structure_field": "structure_type",
        "zip_field": None,
        "join": ("parcel", "address"),
        "county": "Buncombe",
        "state": "NC",
        # NOTE: building_contact_info (owner/occupant phone+email) is
        # intentionally omitted — we never pull personal contact data off a
        # damage-assessment layer.
        "extra_fields": ("use_and_entry_restrictions_as_w",
                         "detailed_evals_recommended_for",
                         "substantial_damage_determinatio",
                         "Source"),
    },
    {
        "key": "buncombe_accela_damage",
        "label": "Buncombe County Accela Helene Damage Parcels (permit system)",
        "url": "https://gis.buncombenc.gov/arcgis/rest/services/Accela/MapServer/7/query",
        "parcel_field": "pin",
        "addr_field": None,               # layer carries pin + DamageType only
        "damage_field": "DamageType",
        "loss_field": None,
        "occupancy_field": None,
        "structure_field": None,
        "zip_field": None,
        "join": ("parcel",),
        "county": "Buncombe",
        "state": "NC",
        "where": "pin IS NOT NULL AND pin<>''",
        # objectIdField is null on this MapServer layer: any resultOffset
        # request 400s ("Pagination request requires either orderBy field or
        # the layer/table needs to have OID Field") unless orderByFields is set.
        "order_by": "pin",
        "page_size": 1000,
    },
    # ROUND 17 (2026-12-15): two real finds out of the 18-county unchecked tail
    # round 16 left open (9 NC + 9 SC individually web-searched and live-verified
    # against this file's own established bar -- parcel/address + a real severity
    # field, not a wrong-shape dead end). All 9 SC counties (Abbeville/Aiken/
    # Allendale/Bamberg/Chester/Fairfield/Hampton/McCormick/Saluda) confirmed no
    # source: Abbeville/Allendale/Bamberg/Fairfield run qPublic with no ArcGIS
    # REST API at all; Aiken's only Helene-adjacent item is a single raw aerial
    # imagery tile (Hopelands park); Chester's "Affected_Parcels" is a
    # boundary/acreage-change tracker (DEED_ACR_1/total_acre/prior_acre/
    # new_acre/change), not damage, and its survey123 form is a generic
    # all-hazards incident-command template; Hampton's AGOL hits are NRCS soil
    # survey layers; Saluda has only pre-2024 orthoimagery; McCormick runs the
    # same WTH GIS ("tgis") platform sc_wthgis_heir_estate.py already uses --
    # pure CAMA schema, no damage field. 7 of 9 NC counties also confirmed no
    # source (Alexander/Alleghany/Macon/Mitchell/Swain/Watauga/Yancey) -- the
    # same wrong-shape categories (flood/HAND footprints, self-report forms,
    # name collisions incl. Mitchell Shire AU and a Hurricane-Francine/person
    # false match for Alexander), see git log for the full per-county writeup.
    # The other 2 NC counties are wired in below.
    {
        "key": "ashe_structure_tracking",
        "label": "Ashe County Helene Structure Tracking (FEMA substantial-damage workflow)",
        "url": (
            "https://services1.arcgis.com/GwaLJVJq0Y6voqEc/arcgis/rest/services/"
            "HeleneAshe/FeatureServer/2/query"
        ),
        "parcel_field": None,              # layer has no parcel/PIN field
        "addr_field": "USER_Address",
        # FEMA damage-percentage brackets ("10-30%", "30-70%", "70-100%",
        # "NONE"), not a word scale -- slotted into _DAMAGE_RANK below by
        # FEMA's own convention rather than translated through a lossy mapping.
        "damage_field": "USER_Initial_damage__descripton",
        # A real numeric repair-cost figure (live-checked: clean digit strings,
        # no embedded text) -- NOT USER_Market_Value__source_, which is the
        # property's assessed value, a different concept from damage/repair cost.
        "loss_field": "USER_Cost_to_repair__source_",
        "occupancy_field": None,
        "structure_field": "USER_Structure_type",   # SF / MH / NR
        "zip_field": None,
        "join": ("address",),
        "county": "Ashe",
        "state": "NC",
        "extra_fields": ("USER_SD_DETER_MINATION__yes_not", "USER_County", "USER_State"),
        # Confirmed on live rows: USER_County/USER_State are always "Ashe"/"NC"
        # (no cross-county name-collision risk on this layer).
        "where": "USER_Address IS NOT NULL AND USER_Address <> ''",
    },
    {
        "key": "avery_parcels_damage",
        "label": "Avery County Helene Parcels Damage Assessment",
        "url": (
            "https://services3.arcgis.com/nJbIFHiSnaX0z0hS/arcgis/rest/services/"
            "Avery_Imagery_Inspections/FeatureServer/12/query"
        ),
        "parcel_field": "PIN",
        "addr_field": "ADDRESS",
        # Only 2 live values, "destroyed"/"major" -- both already in
        # _DAMAGE_RANK from the other word-based sources, no new entries needed.
        "damage_field": "waypoint",
        "loss_field": None,                # no dollar figure on this layer
        "occupancy_field": None,
        "structure_field": None,
        "zip_field": "ZIP",
        "join": ("parcel", "address"),
        "county": "Avery",
        "state": "NC",
        "where": "waypoint IS NOT NULL",
    },
]

# Normalize the many damage-severity spellings across layers onto one ladder so
# downstream scoring can rank them. Higher = worse.
_DAMAGE_RANK = {
    "destroyed": 5,
    "major damage": 4,
    "major": 4,
    "minor damage": 2,
    "minor": 2,
    "affected": 1,
    "inaccessible": 1,
    "unaffected": 0,
    # Buncombe Accela DamageType spellings.
    "natural disaster - destroyed": 5,
    "natural disaster - major damage": 4,
    "natural disaster - inundated": 3,
    "natural disaster - landslide": 3,
    "natural disaster - minor damage/affected": 2,
    # Buncombe ATC-45 placard postings. Red = unsafe (do not enter), yellow =
    # restricted use, green = inspected & usable. Slotted between the county
    # damage words so a red placard outranks a "minor damage" row but not an
    # outright "destroyed" determination.
    "red": 4,
    "yellow": 3,
    "green": 1,
    # Ashe County's FEMA damage-percentage brackets (a different taxonomy from
    # the word-based ones above) -- slotted by FEMA's own convention, not
    # translated through the word scale: <10% affected-tier, 10-30% minor,
    # 30-70% major, >70% destroyed-tier. "none" is the layer's own value for
    # "no damage found" on an inspected structure.
    "none": 0,
    "1-10%": 1,
    "10-30%": 2,
    "30-70%": 4,
    "70-100%": 5,
}

# ATC-45 placard postings we treat as a real structure posting. The layer also
# holds a handful of road/access rows ("access point - open" / "- cloes") that
# are not building assessments and carry no seller signal.
_PLACARD_POSTINGS = {"red", "yellow", "green"}


def _rank(level: Optional[str]) -> int:
    if not level:
        return -1
    return _DAMAGE_RANK.get(str(level).strip().lower(), 0)


def _rec_rank(rec: Optional[dict[str, Any]]) -> int:
    """Severity of a built record, used to pick a winner on key collisions.

    A FEMA substantial-damage determination outranks every plain severity
    word, so a yellow-placard structure that was nonetheless found >=50%
    damaged beats a bare red placard from another layer.
    """
    if not rec:
        return -1
    r = _rank(rec.get("damage_level"))
    if rec.get("substantial_damage") is True:
        r += 10
    return r


def _clean(v: Any) -> Optional[str]:
    if v in (None, "", "<Null>"):
        return None
    s = str(v).strip()
    return s or None


def _to_float(v: Any) -> Optional[float]:
    if v in (None, "", "<Null>"):
        return None
    try:
        f = float(str(v).replace(",", "").replace("$", "").strip())
    except (ValueError, TypeError):
        return None
    # Guard against sentinel junk (e.g. HAZUS -8888 no-data) and negatives.
    if f <= 0 or f > 5e8:
        return None
    return f


def _derive_buncombe_level(attrs: dict[str, Any]) -> Optional[str]:
    """Buncombe PPDR has no severity column. A right-of-entry for debris/demo
    removal is itself the storm-damage signal; a demolition request is the
    strongest tier we can infer, debris the next."""
    svc = (_clean(attrs.get("What_Service_are_you_Requesting")) or "").lower()
    if "demo" in svc:
        return "Demolition Requested"
    if "debris" in svc:
        return "Debris Removal Requested"
    # A recorded ROE with no service string still means an inspected damaged
    # property entered the PPDR program.
    return "PPDR Enrolled"


async def _fetch_layer(c: httpx.AsyncClient, src: dict[str, Any]) -> list[dict[str, Any]]:
    """Page an ArcGIS FeatureServer layer fully into memory (attributes only).

    RAISES on any failure. This function used to ``break`` out of the paging
    loop on a non-200, on an HTTP-200-with-error-body, and on any HTTPError —
    returning whatever partial page set it had already accumulated. That is how
    the enricher stamped 476 leads on one run and 521 on two others: one of the
    five layers flaked, and a short index is indistinguishable from a layer the
    county trimmed. ``LayerHarvest`` in :func:`enrich_with_helene_damage` banks
    the failure and re-raises it.

    ``arcgis_webmap.query_features`` owns the paging + the error-body check +
    the repeated-OBJECTID guard, so the 200-with-error-body case is handled in
    one place rather than re-implemented here.
    """
    out_fields = [f for f in (
        src.get("parcel_field"), src.get("addr_field"), src.get("damage_field"),
        src.get("loss_field"), src.get("occupancy_field"), src.get("structure_field"),
        src.get("zip_field"),
    ) if f]
    out_fields.extend(src.get("extra_fields", ()))
    # NEVER "*": some of these layers carry personal contact columns
    # (the placard layer's building_contact_info), so a source with no
    # enumerated fields is a config bug, not a reason to widen the request.
    fields_param = ",".join(dict.fromkeys(out_fields))
    if not fields_param:
        # A config bug, not a network condition — surface it as a failure so it
        # can never present as "this layer has no damaged parcels".
        raise ValueError(f"helene source {src['key']}: no enumerated outFields")

    attrs = await agw.query_attributes(
        c, src["url"],
        out_fields=fields_param,
        where=src.get("where", "1=1"),
        return_geometry=False,
        # Layers whose objectIdField is null reject any paged request unless an
        # explicit sort is supplied.
        order_by=src.get("order_by"),
        page=int(src.get("page_size", 2000)),
        max_records=_MAX_ROWS_PER_LAYER,
        timeout=40.0,
    )
    if len(attrs) >= _MAX_ROWS_PER_LAYER:
        # Hitting the cap means the layer is bigger than we believe it is, so
        # the index is silently truncated. Fail loudly and raise the cap on
        # purpose rather than ship a partial join table.
        raise RuntimeError(
            f"helene source {src['key']}: hit the {_MAX_ROWS_PER_LAYER}-row cap; "
            "the index would be truncated")
    return attrs


def _index_source(src: dict[str, Any], rows: list[dict[str, Any]]
                  ) -> tuple[dict[str, dict], dict[str, dict]]:
    """Build normalized parcel + address indexes for one source's rows.

    On a key collision keep the WORST damage (highest rank) so the strongest
    signal wins — the same parcel can appear in both Spartanburg layers.
    """
    by_parcel: dict[str, dict] = {}
    by_addr: dict[str, dict] = {}
    can_parcel = "parcel" in src["join"] and src.get("parcel_field")
    can_addr = ("address" in src["join"] and src.get("addr_field")
                and not src.get("addr_is_applicant"))

    for attrs in rows:
        rec = _build_record(src, attrs)
        if rec is None:
            continue
        rank = _rec_rank(rec)
        if can_parcel:
            pk = _normalize_parcel(attrs.get(src["parcel_field"]))
            if pk:
                cur = by_parcel.get(pk)
                if cur is None or rank > _rec_rank(cur):
                    by_parcel[pk] = rec
        if can_addr:
            _ad = _clean(attrs.get(src["addr_field"]))
            # A record with no real house number ("Flat Creek Road", "near 2500") is not indexed
            # by address: a road name alone matches every lot on the road.
            ak = _normalize_addr(_ad) if addr_has_house_number(_ad) else ""
            if ak:
                cur = by_addr.get(ak)
                if cur is None or rank > _rec_rank(cur):
                    by_addr[ak] = rec
    return by_parcel, by_addr


def _build_record(src: dict[str, Any], attrs: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Map one raw ArcGIS row onto the storm_damage schema."""
    if src["key"] == "ashe_structure_tracking":
        # Defensive, not redundant: this file's own Henderson/Hillsborough
        # lesson is "verify a layer's identity, don't trust a name match" --
        # this layer carries its own self-reported county/state per row, so
        # cross-check it rather than just assume every row is really Ashe NC.
        row_county = (_clean(attrs.get("USER_County")) or "").strip().lower()
        row_state = (_clean(attrs.get("USER_State")) or "").strip().upper()
        if row_county and row_county != "ashe":
            return None
        if row_state and row_state != "NC":
            return None

    if src["key"] == "buncombe_ppdr":
        level = _derive_buncombe_level(attrs)
    else:
        level = _clean(attrs.get(src["damage_field"])) if src.get("damage_field") else None

    if src["key"] == "buncombe_placards":
        # Drop the road/access-point rows — not a structure posting.
        if (level or "").lower() not in _PLACARD_POSTINGS:
            return None

    loss = _to_float(attrs.get(src["loss_field"])) if src.get("loss_field") else None
    occ = _clean(attrs.get(src["occupancy_field"])) if src.get("occupancy_field") else None
    structure = _clean(attrs.get(src["structure_field"])) if src.get("structure_field") else None

    # A row with no severity AND no loss AND no occupancy carries no signal.
    if not level and loss is None and not occ:
        return None

    rec = {
        "damage_level": level,
        "estimated_loss": loss,
        "occupancy": occ,
        "source": src["label"],
        "source_key": src["key"],
        "structure_type": structure,
        "county": src["county"],
        "state": src["state"],
    }
    if src.get("addr_field"):
        rec["applicant_address" if src.get("addr_is_applicant") else "matched_address"] = _clean(
            attrs.get(src["addr_field"]))
    if src.get("parcel_field"):
        # the record's own parcel id, as published, so a match can be checked later
        # (2026-12-23: 11 parcel-marked matches sat on a different parcel and could not be seen)
        rec["record_parcel_id"] = _clean(attrs.get(src["parcel_field"]))

    if src["key"] == "buncombe_placards":
        rec["placard"] = (level or "").lower()
        # substantial_damage_determination == yes is the FEMA/NFIP 50%-rule
        # finding: repair cost >= 50% of market value, which forces the owner
        # to bring the whole structure to current code (or demolish) before it
        # can be reoccupied. That is the single hardest sell-instead-of-repair
        # trigger this layer carries.
        sub = (_clean(attrs.get("substantial_damage_determinatio")) or "").lower()
        if sub in ("yes", "no"):
            rec["substantial_damage"] = sub == "yes"
        rec["entry_restrictions"] = _clean(attrs.get("use_and_entry_restrictions_as_w"))
        rec["detailed_eval_recommended"] = _clean(attrs.get("detailed_evals_recommended_for"))
        rec["assessment_program"] = _clean(attrs.get("Source"))
    elif src["key"] == "ashe_structure_tracking":
        # Same FEMA 50%-rule substantial-damage marker as the Buncombe placard
        # layer above, direct on this one rather than derived from a posting.
        sub = (_clean(attrs.get("USER_SD_DETER_MINATION__yes_not")) or "").lower()
        if sub in ("yes", "no"):
            rec["substantial_damage"] = sub == "yes"
    return rec


def _county_match(li: Listing, src: dict[str, Any]) -> bool:
    """Only match a listing against a source in the same county+state, to keep
    parcel/address collisions across counties from cross-contaminating."""
    if li.state and src.get("state") and li.state.upper() != src["state"].upper():
        return False
    lc = (li.county or "").replace(" County", "").strip().lower()
    if not lc:
        # No county on the lead — allow the match (state already agreed) so we
        # don't drop a legit hit just because county wasn't populated upstream.
        return True
    return lc == src["county"].lower()


async def enrich_with_helene_damage(listings: list[Listing]) -> dict[str, int]:
    """Stamp raw['storm_damage'] on listings that match a Helene damage layer.

    Returns a small stats dict for the per-run health artifact.
    """
    stats = {"targets": 0, "matched_parcel": 0, "matched_address": 0, "matched": 0}
    if os.environ.get(ENV_OFF):
        return stats
    if not listings:
        return stats

    # Which counties are even present in this batch? Skip fetching a source
    # whose county has zero leads (e.g. an all-coastal run never touches
    # Henderson/Buncombe).
    present = set()
    for li in listings:
        c = (li.county or "").replace(" County", "").strip().lower()
        st = (li.state or "").upper()
        if c:
            present.add((c, st))
    active = [
        s for s in SOURCES
        if not present or (s["county"].lower(), s["state"].upper()) in present
    ]
    if not active:
        log.info("helene.no_relevant_counties")
        return stats

    # Load every active source once, build indexes.
    #
    # Every source selected for this batch is declared to the guard: losing one
    # mid-run has to fail the enricher, because a join index built from four of
    # five layers stamps fewer leads and looks exactly like a quiet week. main.py
    # already wraps this call and logs helene_damage.failed at ERROR.
    parcel_idx: dict[str, list[tuple[dict, dict]]] = {}  # key -> [(src, rec)]
    addr_idx: dict[str, list[tuple[dict, dict]]] = {}
    guard = LayerHarvest("enrichment_helene_damage", [s["key"] for s in active])
    with guard:
        async with client(timeout=40.0) as c:
            for src in active:
                rows = await guard.harvest(
                    src["key"], lambda s=src: _fetch_layer(c, s))
                log.info("helene.source_loaded", key=src["key"], rows=len(rows))
                by_parcel, by_addr = _index_source(src, rows)
                for k, rec in by_parcel.items():
                    parcel_idx.setdefault(k, []).append((src, rec))
                for k, rec in by_addr.items():
                    addr_idx.setdefault(k, []).append((src, rec))

    if not parcel_idx and not addr_idx:
        log.info("helene.no_index")
        return stats

    for li in listings:
        # Only consider leads in a county we actually loaded a source for.
        candidate_srcs = [s for s in active if _county_match(li, s)]
        if not candidate_srcs:
            continue
        stats["targets"] += 1
        allowed_keys = {s["key"] for s in candidate_srcs}

        best: Optional[dict] = None
        best_via = None

        # 1) Parcel join (strongest — no false positives from fuzzy street match)
        pk = _normalize_parcel(li.parcel_id)
        if pk:
            for src, rec in parcel_idx.get(pk, ()):
                if src["key"] in allowed_keys and (
                    best is None or _rec_rank(rec) > _rec_rank(best)
                ):
                    best, best_via = rec, "parcel"

        # 2) Address join (only if parcel didn't hit)
        # Both sides need a real house number (models.addr_has_house_number: a bare road name
        # and a placeholder like "0 Hamilton Rd" do not count).
        if best is None and addr_has_house_number(li.street_address):
            ak = _normalize_addr(li.street_address)
            if ak:
                for src, rec in addr_idx.get(ak, ()):
                    if src["key"] in allowed_keys and (
                        best is None or _rec_rank(rec) > _rec_rank(best)
                    ):
                        best, best_via = rec, "address"

        if best is None:
            continue

        if not isinstance(li.raw, dict):
            li.raw = {}
        payload = dict(best)
        payload["match_method"] = best_via
        li.raw["storm_damage"] = payload
        stats["matched"] += 1
        if best_via == "parcel":
            stats["matched_parcel"] += 1
        else:
            stats["matched_address"] += 1

    log.info("helene.done", **stats)
    return stats
