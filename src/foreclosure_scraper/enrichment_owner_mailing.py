"""#0 Contactability spine — county GIS owner + MAILING address enrichment.

For every listing with a property address, query the county's ArcGIS REST
parcel layer to pull the **owner name + owner MAILING address** (the taxpayer
mailing address, which is what you actually mail) + parcel id, and derive the
two signals that make a lead actionable:

  - absentee  = owner's mailing address != the property (situs) address
  - out_of_state = owner mails from a different state than the property

Without this, a distress signal is just a name with nowhere to send a letter.
The prior pipeline resolved only situs addresses and left owner/mailing empty
(run_health: 288/4816 mailable, 0 absentee) — this fills that gap.

Endpoints + field names were verified live per county (workflow wf_1dc91254).
ArcGIS REST is open JSON (no token). Counties without an ArcGIS owner/mailing
layer (Anderson SC, Cherokee SC = qPublic-only) are skipped here and handled
via the qPublic stealth path elsewhere.
"""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
import structlog
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)

from . import condo_units, mailing_repair
from .models import Listing, ListingType
from .absentee_rule import line_state
from .gis_fill import plausible_value
from .enrichment_arcgis import (  # SCDOT circuit-breaker
    scdot_walled, mark_host_walled, is_token_error,
)
from .http_client import client  # shared throttled transport (per-host rate limit + timeout hardening)
# Re-export so existing importers keep working; the definition lives in a
# leaf module so a mid-run edit can never leave it half-loaded.
from .mailing_shape import mailing_dict  # noqa: F401  (re-export)
# Same gate enrichment_gis_attrs.apply_gis_attrs() already applies to its own
# point-in-polygon match (DAM MIS-JOIN GATE, 2026-12-22): a NO_SITUS_SOURCES row
# with no real street_address has nothing of its own to bind a GIS match to --
# _match_attrs's address path would land on whoever's parcel happens to be
# nearest the registry's own coordinate, not this row's actual owner (2026-12-23
# classification pass: 75 state_contamination rows in the owner_mailing mismatch
# audit were every one of them this shape). Only skipped when the row DOES carry
# a real street_address -- some NO_SITUS_SOURCES rows get one backfilled from a
# non-GIS source later and are then safe to match on normally.
from .enrichment_gis_attrs import NO_SITUS_SOURCES
from .web_artifact import _is_valid_street_address

log = structlog.get_logger()





# Per-county verified ArcGIS REST parcel layers. `mail`/`situs` list the
# attribute fields to concatenate (in order) into one address string.
# `situs_combined`=True means situs is a single field; otherwise it's components.
COUNTY_GIS: dict[str, dict] = {
    # --- NC ---
    "NC:Buncombe": {"url": "https://gis.buncombecounty.org/arcgis/rest/services/property_bc_dis/MapServer/1",
        "owner": ["owner"], "care_of": "CareOf",
        "mail": ["Address", "CityName", "State", "Zipcode"], "mail_state": "State",
        "situs": ["HouseNumber", "NumberSuffix", "direction", "streetname", "StreetType", "PostDirection"],
        "situs_match": "streetname",  # split situs → LIKE the street-name field, not house#
        # `pin` is the BUILDING's 10 digits; a condominium unit's parcel_id is its own pinnum
        # ('9627023924C0102', condo_units.py), which `pin LIKE` never finds. A unit is matched on
        # `pinnum` (live 2026-10-06, property_bc_dis/MapServer/1?f=json: pinnum string(15)).
        "unit_parcel": "pinnum",
        "parcel": "pin"},
    "NC:Henderson": {"url": "https://gisweb.hendersoncountync.gov/arcgis/rest/services/Parcels/FeatureServer/0",
        "owner": ["PROPERTY_OWNER"],
        "mail": ["OWNER_MAIL_1", "OWNER_MAIL_2", "OWNER_MAIL_3", "OWNER_MAIL_CITY", "OWNER_MAIL_STATE", "OWNER_MAIL_ZIP"],
        "mail_state": "OWNER_MAIL_STATE", "situs": ["LOCATION_ADDR"], "parcel": "PIN"},
    "NC:Rutherford": {"url": "https://gis.rutherfordcountync.gov/server/rest/services/MapMetricsServiceRutherford/MapServer/7",
        "owner": ["Property_Owner"],
        "mail": ["Owner_Mailing_Address_1", "Owner_Mailing_Address_2", "Owner_Mailing_Address_City", "Owner_Mailing_Address_State", "Owner_Mailing_Address_Zip"],
        "mail_state": "Owner_Mailing_Address_State", "situs": ["Physical_Address"], "parcel": "PIN"},
    # 2026-08-03 REPOINT: was cogserver.gastonianc.gov (the CITY of Gastonia
    # server), a 115,066-row copy. The COUNTY's own service is the authority:
    # 117,565 rows, situs 99.97%, mailing state 99.96%. Same column names, so
    # only the URL moves. Layer id is 11 — /FeatureServer/0 is HTTP 500.
    # 2026-09-30: added an explicit out_fields carrying SQFT/YEARBLT/TOTVAL — the
    # same layer `counties_nc.gaston_vacant` already reads for its VacantImpro
    # slice, but this owner/mailing pass (which reaches EVERY Gaston lead, not
    # just vacant parcels) was never given those columns, so the generic
    # building-spec/value extractors below (_extract_specs/_extract_value) had
    # nothing to match even though they support this exact field shape. Verified
    # live 2026-09-30: 91,827 of 118,065 parcels (77.8%) carry SQFT>0; a sample
    # non-vacant row returned SQFT=1102, YEARBLT=1972 (real data, not a
    # silent-death empty response). TOTVAL is the county's tax-assessed total
    # (matches the "totval" value-priority pattern) — feeds tax_value/
    # market_value/assessed_value when missing, same as the existing value path.
    "NC:Gaston": {"url": "https://gis.gastoncountync.gov/publicgis/rest/services/PublicGIS/Parcels/FeatureServer/11",
        "owner": ["CURR_NAME1", "CURR_NAME2"],
        "mail": ["CURR_ADDR1", "CURR_ADDR2", "CURR_CITY", "CURR_STATE", "CURR_ZIPCODE"],
        "mail_state": "CURR_STATE", "situs": ["PHYSSTRADD"], "parcel": "PIN",
        "out_fields": "PIN,CURR_NAME1,CURR_NAME2,CURR_ADDR1,CURR_ADDR2,CURR_CITY,"
                       "CURR_STATE,CURR_ZIPCODE,PHYSSTRADD,SQFT,YEARBLT,TOTVAL"},
    # 2026-08-03 FIELD FIX (URL unchanged). Verified live on real rows:
    #   ADDRESS_1 holds the SECOND OWNER'S NAME ("Rein Lindsay", "Quinn Starr L"),
    #             not an address — it was being concatenated into the mail string.
    #   ADDRESS_2 is the care-of / first mailing line ("%Karen Mcleod President").
    #   ADDRESS_3 is the mailing street ("PO Box 2845", "840 Springdale Rd NE").
    #   CITY/STATE/ZIP_CODE are the MAILING city/state/zip and were omitted
    #             entirely, so `mail_state` was absent and absentee/out_of_state
    #             could never fire — in a resort county with 7,464 out-of-state
    #             owners on the layer.
    #   LEGAL_ADDR is a legal description ("LOT 1 Whitewater Cove 2.00"), not a
    #             situs, so it can't be address-matched; this layer has no situs
    #             column at all → parcel-match only (same as SC:Oconee/SC:Union).
    "NC:Transylvania": {"url": "https://gis.transylvaniacounty.org/server/rest/services/Parcels/MapServer/2",
        "owner": ["OWNER_NAME", "ADDRESS_1"],
        "mail": ["ADDRESS_2", "ADDRESS_3", "CITY", "STATE", "ZIP_CODE"],
        "mail_state": "STATE", "situs": [], "parcel": "PIN"},
    "NC:Polk": {"url": "https://services1.arcgis.com/23uf7jKvz6SRPFWJ/arcgis/rest/services/Parcels/FeatureServer/0",
        "owner": ["OWNAM1", "OWNAM2", "OWNAM3"], "mail": ["OWADR1", "OWCITY", "OWSTA", "OWZIPA"],
        "mail_state": "OWSTA", "situs": ["PHYSICAL_STREET_ADDRESS"], "parcel": "TMS"},
    # 2026-12-15 HOST MIGRATION: the old arcgisserver.lincolncountync.gov host is
    # fully dead -- confirmed live, every path 404s including the bare services
    # root (/arcgis/rest/services?f=json) after its 301 to gis.lincolncountync.gov,
    # so this is a decommissioned deployment, not a renamed single service. Found
    # the replacement by crawling the county's own GIS portal (lincolncountync.gov/289)
    # to its new tax parcel viewer, then its js/config.js for the live map service:
    # gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/MapServer,
    # layer 6 "Parcels" (40 layers total on this service; layer 30 "OwnerName" is an
    # identical duplicate view of the same table, not a separate join). Field names
    # are UNCHANGED from the old dead config (PIN/NAME1/NAME2/ADDRESS1/ADDRESS2/CITY/
    # STATE/ZIP/PHYSICALADDR) -- a straight ArcGIS Server re-deployment keeping the
    # same schema, not a data-model change -- so only the URL moves here. Live-verified
    # against 40 real stuck Lincoln board PINs (not cherry-picked): 37/40 found on the
    # new layer (92.5%), 33/37 of those with both NAME1 and STATE populated (89.2%) --
    # roughly 82.5% of Lincoln's 14,892-row unmailed residual. An earlier 5-PIN spot
    # check got unlucky (2/5 found, both blank) -- same small-sample bias as everything
    # else tonight; the 40-PIN number is the one to trust. NC OneMap does NOT cover
    # Lincoln as a fallback (cntyname='LINCOLN' returns 0 rows on the statewide layer,
    # a real coverage gap in that mirror, same class as the documented Hoke gap) -- this
    # was Lincoln's ONLY live owner/mailing path, hence the zero-coverage blackout.
    # SCOPE NOTE: the dead host also serves 11 OTHER modules (enrichment_arcgis,
    # enrichment_county_phone, parcel_cache, enrichment_tax_relief, nc_lincoln_bulk,
    # enrichment_assessor_photo, comps_lincoln verifier, lincoln_vacant scraper,
    # assessor_cards/lincoln_nc, lincoln_code_violations, arcgis_distress_layers) --
    # deliberately NOT touched here. Each needs its own layer number off the new
    # 40-layer service and its own live verification; that is a separate, larger
    # "Lincoln County host migration" task, not rolled into this one-file fix.
    "NC:Lincoln": {"url": "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/MapServer/6",
        "owner": ["NAME1", "NAME2"], "mail": ["ADDRESS1", "ADDRESS2", "CITY", "STATE", "ZIP"],
        "mail_state": "STATE", "situs": ["PHYSICALADDR"], "parcel": "PIN"},
    "NC:Mitchell": {"url": "https://mapping.mitchellcountync.gov/arcgis/rest/services/WebMapNew/MapServer/12",
        "owner": ["Owner1", "Owner2"], "mail": ["MailAddr", "MailCity", "MailState", "MailZip"],
        "mail_state": "MailState", "situs": ["LocAddr"], "parcel": "PIN"},
    # ROOT CAUSE (2026-12-22/23): this was "parcel": "PIN" -- WRONG FIELD. Burke's board
    # parcel_id values ("23452", short) are this layer's Record_Number field, NOT its PIN
    # field (10-digit, "2627750847", an unrelated numbering scheme). Querying PIN LIKE
    # '%23452%' against this 59,048-row layer found a coincidental substring hit on some
    # unrelated parcel's PIN almost every time, and the old confirmation logic (both here
    # and in owner_mailing_scale_county.py's _pid_confirms_match) just trusted the LIKE
    # hit -- never checked the returned row's own field value for an EXACT match. Burke's
    # 2026-12-22 owner-mailing scale-up measured 1.2% same_surname (should be 80-90%,
    # per Cleveland's identical run); a 25-row hand-read + live re-query by Record_Number
    # confirmed 24/25 were wrong-parcel matches, fully explained by this field mismatch.
    # Reverted (data/undo/burke_owner_mailing_REVERTED_*.json) -- see that commit/note.
    "NC:Burke": {"url": "https://gis.morgantonnc.gov/server/rest/services/General/Parcels_Only/FeatureServer/0",
        "owner": ["Property_Owner"], "mail": ["Owner_MA"], "mail_combined": True,
        "situs": ["Property_Address"], "parcel": "Record_Number"},
    "NC:McDowell": {"url": "https://services9.arcgis.com/ETP7IuCigkUz7iI9/arcgis/rest/services/McDowell_Parcels/FeatureServer/0",
        "owner": ["ownname", "ownname2"], "mail": ["mailadd", "munit", "mcity", "mstate", "mzip"],
        "mail_state": "mstate", "situs": ["siteadd"], "parcel": "parno"},
    # Cleveland resolves to NC OneMap statewide service (also a fallback for any NC county).
    "NC:Cleveland": {"url": "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1",
        "owner": ["ownname", "ownname2"], "mail": ["mailadd", "munit", "mcity", "mstate", "mzip"],
        "mail_state": "mstate", "situs": ["siteadd"], "parcel": "parno", "county_field": "cntyname"},
    # 2026-11-16: Hoke was previously relying on the NC OneMap statewide fallback
    # (NC_STATEWIDE_FALLBACK_COUNTIES in nc_heir_estate_parcels.py) like most NC
    # counties -- but live-verified that fallback's OneMap mirror of Hoke carries
    # BLANK ownname/ownname2 on every sampled row (confirmed via returnCountOnly:
    # the heir/estate WHERE clause against OneMap scoped to cntyname='HOKE' returns
    # 0, vs the county's OWN layer below returning 650 real hits for the identical
    # pattern). This is a data gap in the statewide mirror for this one county, not
    # a code bug -- same situation every OTHER dedicated NC entry above already
    # exists to work around. The county's own ArcGIS Server (maps.hokecounty.org,
    # plain HTTP/JSON, no token, no CAPTCHA/WAF) was already identified and its
    # field names already confirmed live in a prior session (see parcel_cache.py's
    # own 2026-11-06 "Hoke" PARCEL_LAYERS comment) -- re-confirmed live again here
    # against the layer's own ?f=json schema before adding this entry. OWNER_NAME/
    # OWNER_NA_1 retitle real decedent parcels ("LOCKLEAR, INEZ S." / "LIFE ESTATE"
    # live-sampled, mailing address diverging from situs -- a real absentee-heir
    # row); TWN_PIN is the board's real Hoke parcel id (matches parcel_cache's
    # id_fields). No county_field needed -- this is a dedicated single-county
    # layer, not a shared statewide one.
    "NC:Hoke": {"url": "https://maps.hokecounty.org/server/rest/services/Parcels/MapServer/0",
        "owner": ["OWNER_NAME", "OWNER_NA_1"],
        "mail": ["MAILING_AD", "MAILING__1", "CITY", "STATE_OR_C", "ZIP_CODE"],
        "mail_state": "STATE_OR_C", "situs": ["PHY_ADDRES"], "parcel": "TWN_PIN"},
    # 2026-11-18 gap_matrix built-not-verified sweep (heir_estate column, round 29
    # continuation). gap_matrix named "county GIS: lenoirco.maps.arcgis.com" as a source
    # never checked. The org's webapp viewer (item 68c0618065d04f1182fb86cb5b6647de) only
    # names its layer by ArcGIS Online's public item-data JSON; resolved live to
    # Parcels_Zoning_Addressing/FeatureServer/6 ("Parcels", 9 sibling layers on the same
    # service, id 1 is roads -- do not repoint there). Live-queried: Name1 LIKE '%HEIRS%'
    # OR '%ESTATE%' returns 1,215 real rows (e.g. "HOLMES ADELL HEIRS" / Name2 "C/O BESSIE
    # HOLMES LANIER", "BROWN CLARENCE EDWARD HEIRS" / "C/O JESSICA BROWN") -- Name2 is
    # always either null or a "C/O <name>" line, never a second owner, so it is CareOf
    # here (Buncombe's shape), not a second "owner" field (Gaston's shape). NCPIN
    # ("3584-21-4629") is the statewide-format PIN, used over the county-internal
    # ParcelNum ("4629") so this joins the same way every other NC county's board rows do.
    "NC:Lenoir": {"url": "https://services3.arcgis.com/bDx73HOFAO3oSeDq/arcgis/rest/services/"
                         "Parcels_Zoning_Addressing/FeatureServer/6",
        "owner": ["Name1"], "care_of": "Name2",
        "mail": ["Addr1", "City", "State", "Zip"],
        "mail_state": "State", "situs": ["PhysStrAdd"], "parcel": "NCPIN"},
    # 2026-11-19 (round 70): Carteret had NO entry here at all -- this is the
    # SAME parcel MapServer layer enrichment_cama_condition.py's CAMA_SOURCES
    # already reads (Condition/Grade/Y_BLT_HOUSE, PIN15, live 95.3% match,
    # round 69) and enrichment_recorded_comps.py's RECORDED_COMP_CONFIG
    # already configures (SALE_PRICE/SaleDate/HtdSqFt, added 2026-08-19) --
    # but recorded_comps.enrich() only reads THIS dict's `url`
    # (`COUNTY_GIS.get(f"{state}:{county}", {}).get("url")`), and with no
    # "NC:Carteret" key that was always None, so every Carteret lead was
    # skipped before any network call (round 69 finding, confirmed live
    # round 70: adding just the url unblocks recorded_comps; the owner/mail/
    # situs/parcel/out_fields below are this module's own, separate benefit).
    # Live-verified round 70 (2026-11-19), 600-PIN15 batch against the
    # UNCHANGED layer: 594/600 (99.0%) PIN15 match; of matched, OWNER
    # populated 594/594 (100%), MAIL_ADDRESS1 592/594 (99.7%), MAIL_STATE
    # 581/594 (97.8%), PropertyAddress situs 502/594 (84.5%). FullMailingAddress
    # is a dead field on this layer (0/594 populated) -- use the MAIL_ADDRESS1/
    # 2 + MAIL_CITY + MAIL_STATE + MAIL_ZI5 components instead. BEDROOMS/
    # BATHROOMS match this module's generic _extract_specs patterns (bare
    # "bedrooms"/"bathrooms") and backfill Listing.bedrooms/bathrooms where
    # missing; HtdSqFt/TOT_SQ_FT/Y_BLT_HOUSE do NOT match any existing
    # _extract_specs pattern (htdsqft/tot_sq_ft/y_blt_house are not shaped
    # like the patterns' alternatives) so they are deliberately left out of
    # out_fields here -- year_built is already filled for this county by
    # enrich_cama_condition's own dedicated Y_BLT_HOUSE read, and a TOTAL
    # value field (Total_EMV) exists on the layer but matches none of
    # _VALUE_PRIORITY's patterns verbatim, so value is correctly left to
    # _resolve_one's existing NC-OneMap value-supplement fallback rather than
    # risked here (LAND_VALUE alone, with no matching improvement field,
    # would make _extract_value's land+improvement fallback return the LAND
    # value as if it were the total -- not touching that shared fallback in
    # this county-scoped change).
    "NC:Carteret": {"url": "https://arcgisweb.carteretcountync.gov/arcgis/rest/services/"
                          "Layers/Parceldata/MapServer/0",
        "owner": ["OWNER", "OWNER2"],
        "mail": ["MAIL_ADDRESS1", "MAIL_ADDRESS2", "MAIL_CITY", "MAIL_STATE", "MAIL_ZI5"],
        "mail_state": "MAIL_STATE", "situs": ["PropertyAddress"], "parcel": "PIN15",
        "out_fields": "PIN15,OWNER,OWNER2,MAIL_ADDRESS1,MAIL_ADDRESS2,MAIL_CITY,MAIL_STATE,"
                       "MAIL_ZI5,PropertyAddress,BEDROOMS,BATHROOMS"},
    # --- SC ---
    # 2026-08-03 REPOINT: the old AGOL layer (services9…/Parcel_and_CAMA_Feb_1_2021)
    # is a 29,402-row MUNICIPAL extract — it can only answer ~16% of the 8,919
    # Spartanburg board leads. The county's own CAMA FeatureServer carries the
    # FULL roll: 181,369 card-level rows, 163,059 primary cards (CardNumber=1).
    # Parcel key is MAPNUMBER (unique per parcel); GISParcelNumber is NOT unique
    # (condos share a polygon), so it is not used as the join field here.
    # 2026-12-15 FOLLOW-UP: this comment's own prior claim -- "GISParcelNumber is NOT
    # unique (condos share a polygon), so it is not used as the join field here" -- is
    # still TRUE, but no longer means "never use it": enrichment_cama_condition.py's
    # fallback_pin_field fix (same night) found 85.5% of Spartanburg's untagged
    # condition_cama residual carries GISParcelNumber, not MAPNUMBER, as parcel_id (a
    # scraper writing the wrong field going back to before round 69's 9aef867d fix).
    # The SAME identity gap costs owner_mailing matches too. What changed to make this
    # safe: _match_attrs() now guards every alt_parcel match (added this same commit) --
    # live-confirmed 29/1,767 real distinct GISParcelNumber values collide across >1
    # MAPNUMBER (condo/subdivided-lot clusters, up to 15-way); the guard skips those
    # instead of guessing, so a wrong owner/mailing stamp here is structurally
    # prevented rather than merely unlikely. See tests/test_owner_mailing_alt_parcel_guard.py.
    "SC:Spartanburg": {"url": "https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0",
        "owner": ["OwnerName", "TaxpayerName"], "mail": ["StreetAddress", "City", "State", "Zip"],
        "mail_state": "State", "situs": ["PropertyLocation"], "situs_match": "StreetName",
        "parcel": "MAPNUMBER", "alt_parcel": "GISParcelNumber", "where_suffix": "CardNumber=1"},
    # Verified live 2026-08-03: 66,417 rows, NAME1 populated on 66,365, ADD1 on
    # 66,353, LOCADD (situs) on 57,009, STATE on 66,346. URL/fields unchanged —
    # what was actually capping this county was the 25-row situs scan (see
    # `_scan`): the street-word LIKE this matcher fires returns 142-324 rows here.
    # outFields is enumerated (no `*`); the layer carries no contact/ID column.
    "SC:Pickens": {"url": "https://services1.arcgis.com/59960rq18IxUcAVI/arcgis/rest/services/Pickens_Open_data/FeatureServer/6",
        "owner": ["NAME1", "NAME2"], "mail": ["ADD1", "CITY", "STATE", "ZIP"],
        "mail_state": "STATE", "situs": ["LOCADD"], "parcel": "PIN",
        "out_fields": "PIN,NAME1,NAME2,ADD1,CITY,STATE,ZIP,LOCADD,ACRES,TAXYEAR"},
    # 2026-08-03 REPOINT: was PARCELDATA_owner_Assr/MapServer/1, the JOINED
    # polygon view — 63,384 rows, current_owner populated on 62,406. Oconee's
    # parcel layers proper (CitizenServe/1 'Parcels', Parcels_OpenData/0) carry NO
    # owner and NO mailing at all, so the assessor TABLE is the county's only
    # machine-readable mail spine: 68,145 rows with current_owner AND owner_street
    # populated on ALL of them (+4,761 rows, +5,739 owners over the joined view).
    # Field names verified live off the layer's own metadata; parcel key is `pin`
    # (dashed TMS, space-padded — '002-00-01-001'), matching board parcel_ids.
    # objectIdField is null on this table, hence the explicit `order_by` for paging.
    # Still situs-less (no address column exists on ANY Oconee owner layer), so
    # this county stays parcel-match only — street-only leads cannot resolve here.
    "SC:Oconee": {"url": "https://arcserver2.oconeesc.com/arcgis/rest/services/CitizenServe/MapServer/5",
        "owner": ["current_owner"], "mail": ["owner_street", "owner_citystate", "owner_zip"],
        "situs": [], "parcel": "pin", "order_by": "pin",
        "out_fields": "pin,current_owner,owner_street,owner_citystate,owner_zip,deed_book,deed_page,proval_acres"},
    # 2026-08-03 NEW, 2026-09-30 SCHEMA-DRIFT FIX (this session). Anderson had no
    # COUNTY_GIS entry at all until 2026-08-03: it fell through to the statewide
    # SCDOT layer, which is now token-walled, leaving the local bulk roll
    # (sc_parcel_mailing) as the ONLY path — and that path is dark on any host
    # whose SQLite cache is missing or stale. This is the live spine behind it.
    # The service lives on the CITY of Anderson server under a folder named
    # "WaterUtilities", but the layer is LocalGovernment.DBO.Parcels_County —
    # verified parcel/assessment data, NOT utility customers.
    #   2026-09-30: re-verified live (independent GET against
    # .../FeatureServer/0?f=json, plus a live /query) and found the 2026-08-03
    # field list above no longer matches: OWNER, OWNER_ADDR, CITY, ZIPCODE and
    # PREV_OWNER DO NOT EXIST on the schema today (drifted since then). The live
    # field list is: TMS, TAX_DIST, DBOOK, DPAGE, PARENT, DIMENSIONS, PHYS_ADDR,
    # SALE_PRICE, MRKT_VALUE, SALE_YEAR, JOINFLD, DESCRIPTIO, TAXOWNSTR, CPLAT,
    # RATIO, ACPASS_LOOKUP. TAXOWNSTR is the only owner-shaped column left and is
    # confirmed always-null live (same masking enrichment_arcgis.py's
    # SC_GIS["Anderson"] pinned independently today, commit 55f6d2a1) — it is
    # deliberately NOT wired as `owner` here, same reasoning as there: it would
    # only ever resolve to empty, and risks false-matching a real owner column
    # on some other county later if added to a shared alias list. PHYS_ADDR
    # (situs) and MRKT_VALUE/SALE_PRICE/SALE_YEAR/DBOOK/DPAGE ARE live and
    # non-null (confirmed live 2026-09-30: TMS 2140004023 → PHYS_ADDR
    # "413 WYATT RD", MRKT_VALUE 364280, TAXOWNSTR null).
    #   Because ArcGIS silently DROPS an unknown outFields name instead of
    # erroring (still HTTP 200; the field is just absent from the response),
    # querying the old OWNER/OWNER_ADDR/CITY/ZIPCODE fields never surfaced as a
    # visible failure — `owner`/`mailing` below just came back "", which used
    # to trip _build_result's "no owner and no mailing -> discard" gate and
    # silently threw away every real situs+value hit this spec found. Anderson
    # is now wired situs+value-only (owner/mail left empty on purpose), matching
    # SC_GIS["Anderson"]'s shape, and _build_result's gate now also accepts a
    # situs-only or value-only match so this county's real data flows again.
    # Real Anderson owner names still come only from the offline
    # sc_parcel_mailing bulk roll (see _from_bulk_roll above), unaffected by
    # this change — that roll is tried before this live spec on every lookup.
    "SC:Anderson": {"url": "https://gis.cityofandersonsc.com/arcgis/rest/services/WaterUtilities/County_Parcels/FeatureServer/0",
        "owner": [], "mail": [],
        "situs": ["PHYS_ADDR"], "parcel": "TMS",
        "out_fields": "TMS,PHYS_ADDR,MRKT_VALUE,SALE_PRICE,SALE_YEAR,DBOOK,DPAGE"},
    "SC:Laurens": {"url": "https://laurenscountygis.org/arcgis/rest/services/Pebble/TaxParcel/MapServer/5",
        "owner": ["Owner"], "mail": ["Mailing_Address", "Mailing_City_State_ZIP"],
        "situs": ["Property_Address"], "parcel": "TMS"},
    "SC:Union": {"url": "https://services6.arcgis.com/xQgypOVdY84tFTiW/arcgis/rest/services/UNION_SC_PARCELS_WFL1/FeatureServer/2",
        "owner": ["Name"], "mail": ["Address_1", "Address_2", "Address_3"],
        "situs": [], "parcel": "ParcelID"},  # situs on a different layer → parcel-match only
    # York SC — full county parcel layer w/ owner, mailing, situs, sale, sqft, values.
    # Verified 2026-08-22: 67 fields, live data, no auth.
    "SC:York": {"url": "https://services1.arcgis.com/2AGLxyiJoNiVHKwq/arcgis/rest/services/Parcels/FeatureServer/0",
        "owner": ["Owner1", "Owner2", "Owner3"],
        "mail": ["MailAddr1", "MailAddr2", "MailApt", "MailCity", "MailState", "MailZip"],
        "situs": ["PropertyAddress"], "parcel": "ParcelID",
        "alt_parcel": "TAXMAPID",
        "value": ["AprTotVal"],
        "sqft": ["FinishedSQFT"],
        "year_built": ["YearBuilt"],
        "sale": ["SalePrice"],
        "out_fields": "ParcelID,TAXMAPID,Owner1,Owner2,Owner3,MailAddr1,MailAddr2,MailApt,MailCity,MailState,MailZip,PropertyAddress,AprTotVal,FinishedSQFT,YearBuilt,SalePrice,TransferBook,TransferPage"},
    # Chester SC (t_d201c596, 2026-12-24) -- county's own ArcGIS Online layer (rjackson_ChesCnty),
    # 22,300 parcels, no token. Mailing block Mailing_Ad + Mailing__1 (city/state) + Zip_Code.
    # Layer ids are dashed 3-2-2-3-3 ('047-00-00-066-000'); the board's heir-estate rows carry the
    # same 13 digits undashed, so `pid_groups` adds the dashed LIKE candidate. No situs on layer.
    "SC:Chester": {"url": "https://services8.arcgis.com/7uCc8YS9s04rg0sr/arcgis/rest/services/Parcels_10_7_24/FeatureServer/0",
        "owner": ["Name_1", "Name_2"], "mail": ["Mailing_Ad", "Mailing__1", "Zip_Code"],
        "situs": [], "parcel": "Map_Number", "pid_groups": (3, 2, 2, 3, 3),
        "out_fields": "Map_Number,Name_1,Name_2,Mailing_Ad,Mailing__1,Zip_Code"},
    # Hampton SC (t_d201c596) -- county's own ArcGIS Online layer (hamptoncountyscgis),
    # 14,871 parcels, no token. Address1/Address2/ZIP_Code are the OWNER MAILING block (the
    # layer has no state column; Address2 is 'CITY ST'). Layer ids are dashed 3-2-2-3 with a
    # trailing dot ('009-00-00-001.'); the board's heir-estate rows are the 10 digits undashed.
    "SC:Hampton": {"url": "https://services8.arcgis.com/6eabNhFouHU5vuYk/arcgis/rest/services/Parcels_Published_view/FeatureServer/1",
        "owner": ["Name1", "Name2"], "mail": ["Address1", "Address2", "ZIP_Code"],
        "situs": ["Street_Number_E911", "Street_Name_E911"], "parcel": "Parcel_polygons_TMS",
        "pid_groups": (3, 2, 2, 3),
        "out_fields": "Parcel_polygons_TMS,Name1,Name2,Address1,Address2,ZIP_Code,Street_Number_E911,Street_Name_E911,Tot_Market_Appr",
        "value": ["Tot_Market_Appr"]},
    # Charleston SC — limited layer (PID, OWNER, ADDR only, no mailing).
    # Verified 2026-08-22: 10 fields, live, no auth. Parcel-match only.
    "SC:Charleston": {"url": "https://services1.arcgis.com/G0z1RCvykC1mcsVI/arcgis/rest/services/Parcels/FeatureServer/0",
        "owner": ["OWNER"], "mail": [],
        "situs": ["ADDR"], "parcel": "PID"},
    # Beaufort SC — delinquent tax parcels only (not full roll), but has
    # OWNER_NAME, SITUSADDR, PIN, BALANCEDUE. Useful for delinquent-tax leads.
    "SC:Beaufort": {"url": "https://services.arcgis.com/mbPLXL6SDfBjrAmS/arcgis/rest/services/InteractiveTaxMap2021_OctoberUpdate/FeatureServer/0",
        "owner": ["OWNER_NAME"], "mail": [],
        "situs": ["SITUSADDR"], "parcel": "PIN",
        "delinquent_balance": ["BALANCEDUE"]},
}
# Cherokee SC: no ArcGIS owner/mailing layer (qPublic-only) → not here.

_NUM_STREET = re.compile(r"^\s*(\d+)\s+(.+?)\s*$")


def _norm(s: str) -> str:
    # Collapse runs of whitespace too: several rolls pad columns into fixed-width
    # slots (Anderson PHYS_ADDR = 'SPRINGSIDE        300 SPRINGSIDE CIR'), and a
    # raw double space made every substring comparison against it fail.
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", "", (s or "").lower())).strip()


def _has_house_number(num: str, norm_situs: str) -> bool:
    """House number present as a WHOLE token in a normalized situs string.

    Was a bare `num in situs` substring test, which matches '144' inside '1440'.
    That was survivable while the candidate scan was capped at 25 rows; now that
    we page up to 1500 candidates, a substring test would hand back the wrong
    parcel — and a wrong parcel means a letter mailed to a stranger. Every
    configured layer's situs (Pickens 'LOCADD'='144 PORTER RD', Anderson
    'PHYS_ADDR'='SPRINGSIDE  300 SPRINGSIDE CIR', Buncombe's split
    HouseNumber+streetname join) carries the number as its own token."""
    return num in norm_situs.split()


# Several rolls store the mailing ZIP as an integer or as a run-together ZIP+4
# ('296300000', '296708823'), and a missing ZIP arrives as literal 0. Left alone
# those land in the mailing string as '296300000' / '0', which is not a mailable
# address. Normalize the trailing ZIP token only — never the street or city.
def _clean_mailing(mailing: str) -> str:
    if not mailing:
        return mailing
    out = re.sub(r"\s+", " ", mailing).strip()
    out = re.sub(r"\s+0$", "", out)                       # ZIP absent -> integer 0
    out = re.sub(r"\b(\d{5})0000$", r"\1", out)           # ZIP+4 padded with zeros
    out = re.sub(r"\b(\d{5})(\d{4})$", r"\1-\2", out)     # real ZIP+4 -> ZIP5-ZIP4
    return out.strip()


def _valid_mailing_street(mailing: str) -> bool:
    """A mailing address is only deliverable with a street number or a PO Box.

    Found live (2026-12-22, Columbus NC): a GIS record with a blank mailadd and
    a garbage mcity/mzip ("EVERGREEN NC", "1") produced a mailing string of just
    city+state+zip with no street line at all -- not a real address, but it
    passed through unblocked because nothing checked for a street component."""
    if not mailing:
        return False
    s = mailing.strip().upper()
    if re.match(r"^P\.?\s*O\.?\s*BOX\b", s):
        return True
    return bool(re.match(r"^\d", s))


def _pid_variants(parcel_id: str) -> list[str]:
    """Ordered, de-duped LIKE candidates for a parcel id.

    ROOT CAUSE (2026-06-25): the old code only tried the *stripped* form
    (re.sub('[^A-Za-z0-9]','',pid)). But several SC/NC parcel layers store the
    TMS/PIN WITH dashes (Pickens '5038-08-97-3519', Oconee '120-01-01-028',
    Transylvania '9506-68-2123-000'), so `PIN LIKE '%503808973519%'` returned
    zero rows even though the dashed form matches exactly. Pickens alone is
    1358 leads with a parcel_id and ~2% resolved because of this. We now try,
    in order: the raw id, the id minus any trailing ' 000'/'-000' card suffix
    (Union '104-00-00-015 000' → '104-00-00-015'), and the fully-stripped id.

    ROOT CAUSE 2 (2026-12-09/16): the suffix regex only stripped EXACTLY 3
    zeros after a separator, built for Union's one sample. Buncombe's board
    parcel_id ends in a LONGER all-zero card/unit placeholder fused onto the
    last dash-group ('9696-02-7803-00000', 5 zeros) -- the character 3 before
    the end is another '0', not a separator, so the old regex silently did
    nothing, and `enrich_tax_relief()` never saw a candidate matching the live
    layer's dashless 10-digit `pin` field (confirmed: the live layer is
    `pin='9696027803'` -- first 3 dash-groups concatenated, the 00000 group
    dropped entirely, not just shortened). Generalized the suffix regex to any
    LENGTH of trailing zeros (`0+` not `0{3}`), and added a 4th candidate that
    chains both transforms (suffix dropped, THEN separators stripped) since
    neither existing variant ever combined them -- confirmed live against two
    real Buncombe board rows (9696-02-7803-00000 -> pin 9696027803 / owner
    ATKIN ANTONY JUDE; 0646-44-1256-00000 -> pin 0646441256 / owner VESS
    THEODORE M, both exact matches on the live Property_2025 layer; the old
    2-candidate list returns zero features for both).

    NOT a fix for Carteret's separate 2026-12-09 owner_mailing regression,
    despite initial suspicion in project memory: Carteret's board parcel_id
    has NO separator at all ('634603235674000', pure digits) so neither the
    old nor the new suffix regex ever fires either way -- live-confirmed the
    RAW candidate (variant 1, unchanged) already matches Carteret's PIN15
    field exactly (634603235674000 -> owner BASS BRANDON, exact match). That
    regression has a different, still-unknown root cause."""
    raw = (parcel_id or "").strip()
    out: list[str] = []

    def _add(v: str) -> None:
        v = (v or "").strip()
        # ArcGIS LIKE: escape single quotes; bail on anything that would make
        # a useless/over-broad wildcard.
        if v and len(v) >= 4 and v not in out:
            out.append(v)

    _add(raw)
    # trailing card/sub-parcel placeholder some exports append (' 000', '-000',
    # '.000', or a longer all-zero group like '-00000') -- any length, as long
    # as it is a distinct separator-delimited group, never a bare digit run.
    suffix_stripped = re.sub(r"[\s.\-]0+$", "", raw)
    _add(suffix_stripped)
    _add(re.sub(r"[^A-Za-z0-9]", "", raw))
    # suffix dropped AND separators stripped -- the combination neither of the
    # above two produces alone, needed when the live layer stores the PIN both
    # dashless AND without the card/unit placeholder (Buncombe's tax_relief).
    _add(re.sub(r"[^A-Za-z0-9]", "", suffix_stripped))
    return out


def _dashed_variants(parcel_id: str, groups: tuple) -> list[str]:
    """Dashed form of an undashed all-digit id, for layers that store 'NNN-NN-NN-NNN'.
    Only fires when the digit count equals sum(groups); otherwise returns []."""
    d = re.sub(r"[^0-9]", "", parcel_id or "")
    if len(d) != sum(groups):
        return []
    parts, i = [], 0
    for g in groups:
        parts.append(d[i:i + g])
        i += g
    return ["-".join(parts)]


def _pid_exact(cands: list[str], value) -> bool:
    """True only if `value` -- a field value a live GIS layer actually returned -- is the
    SAME parcel id as one of this listing's own `_pid_variants(li.parcel_id)` candidates,
    once formatting differences (case, dashes/periods/spaces) are normalized away on both
    sides. Never by substring/LIKE containment.

    ROOT CAUSE this closes (2026-12-22/23, Burke): a `LIKE '%cand%'` query only PROPOSES a
    row -- it was being trusted as a confirmed match with no check at all that the row's own
    parcel field actually equals the candidate, not just contains it somewhere. Against a
    layer with tens of thousands of rows, a short numeric candidate (Burke's board ids are
    4-5 digits) finds a coincidental substring hit in some unrelated row's id almost every
    time. Measured live: Burke's owner-mailing scale-up matched 1.2% same_surname where
    Cleveland's identical run (ids genuinely compatible with the field queried) got 79%; a
    25-row hand-read confirmed 24/25 were wrong-parcel hits purely from this.

    Deliberately exact-id-only, no corroborating-field escape hatch: a second field (situs
    address, owner name) agreeing is already how `_match_attrs`'s OWN separate situs-fallback
    branch works when there is no parcel_id match at all -- reusing that same fuzzy logic to
    override a failed exact-id check here would just reintroduce the same class of bug one
    layer down. Owner name and mailing address are per-parcel facts (see the comment at this
    function's main call site); a wrong guess here is worse than no match."""
    if not value:
        return False
    v = re.sub(r"[^A-Za-z0-9]", "", str(value)).upper()
    if not v:
        return False
    for cand in cands:
        c = re.sub(r"[^A-Za-z0-9]", "", cand).upper()
        if c and c == v:
            return True
    return False


_ENTITY_MARKERS = {
    "LLC", "LLP", "LP", "LLLP", "INC", "CORP", "CORPORATION", "COMPANY", "TRUST",
    "TRUSTEE", "CHURCH", "SCHOOL", "ASSOCIATION", "FOUNDATION", "MANAGEMENT",
    "PROPERTIES", "PARTNERSHIP", "BANK", "MINISTRIES", "BAPTIST", "METHODIST", "LTD",
    # business-name words with no corporate suffix at all (2026-12-22, parent
    # follow-up on the Burke scale-up: "SMITH CONTRACTING SERVICES" -- a plain
    # business name, no LLC/Inc -- was falling through to surname comparison
    # and coming out "different_surname" against the tax-roll individual).
    "CONTRACTING", "SERVICES", "HOLDINGS", "ENTERPRISES", "GROUP", "PARTNERS",
    "REALTY", "INVESTMENTS", "RENTALS", "CONSTRUCTION", "BUILDERS", "DEVELOPERS",
    "DEVELOPMENT",
}

# Government bodies get their OWN class, not lumped into "entity" -- a sale to
# a city/county/state/federal body is a different fact for the owner-mailing
# audit than a sale to a private company (2026-12-22 parent follow-up; the
# live example was "UNITED STATES OF AMERICA" on Burke's tax roll).
_GOV_MARKERS = {
    "CITY", "COUNTY", "STATE", "TOWN", "DEPARTMENT", "AUTHORITY", "MUNICIPAL",
    "FEDERAL",
}
_GOV_PHRASE = re.compile(r"\bUNITED STATES\b|\bU\.?\s*S\.?\s*GOVERNMENT\b", re.I)


def _is_entity_name(name: str) -> bool:
    words = set(re.sub(r"[^A-Z0-9 &]", "", (name or "").upper()).split())
    return bool(words & _ENTITY_MARKERS)


def _is_government_name(name: str) -> bool:
    if _GOV_PHRASE.search(name or ""):
        return True
    words = set(re.sub(r"[^A-Z0-9 &]", "", (name or "").upper()).split())
    return bool(words & _GOV_MARKERS)


def _surname(name: str) -> str:
    """The first word of a tax-roll/GIS owner name is its surname, given this
    package's observed format ('SURNAME FIRSTNAME MIDDLE' or 'SURNAME, FIRSTNAME')."""
    s = re.sub(r"[^A-Z ]", "", (name or "").upper().replace(",", " ")).strip()
    words = s.split()
    return words[0] if words else ""


def owner_of_record_differs(tax_owner: Optional[str], record_owner: Optional[str]) -> Optional[dict]:
    """A fact only -- never fed to scoring here. Compares the lead's own tax-roll
    owner_name against the parcel record's owner (county GIS / NC OneMap), by
    surname, since billing and deed records lag each other after a sale, death
    or estate transition. 'same_surname' covers an exact-name match too (the
    strongest case of "same"). 'government' when either side names a city,
    county, state or federal body -- checked before 'entity' since a sale to
    a government body is a different fact than a sale to a private company.
    'entity' when either side names a company, trust, church, or other
    business (with or without a corporate suffix) rather than a person --
    surname comparison does not apply to either."""
    if not tax_owner or not record_owner:
        return None
    if _is_government_name(record_owner) or _is_government_name(tax_owner):
        return {"class": "government"}
    if _is_entity_name(record_owner) or _is_entity_name(tax_owner):
        return {"class": "entity"}
    ta, ra = _surname(tax_owner), _surname(record_owner)
    if not ta or not ra:
        return None
    return {"class": "same_surname" if ta == ra else "different_surname"}


def _is_absentee(prop_addr: Optional[str], mailing: Optional[str],
                 city: Optional[str] = None, zip_code: Optional[str] = None,
                 state: Optional[str] = None) -> Optional[bool]:
    """Does the owner mail from somewhere other than the property? True / False / None.

    prop_addr is the GIS situs when available, else the listing's own street address. None
    means unknown (no mailing, no real house number, a PO box, or a comparison that cannot be
    decided): unknown earns no absentee bonus and opens no route to WARM. The comparison is
    absentee_rule.absentee_decision: house number, whole street name, normalised suffix, then
    the property's city or zip when the row has one. It replaced a substring / word-subset
    test that read '1407 DOGWOOD ROAD' against '1407 DOGWOOD RD WEST COLUMBIA SC' as absentee."""
    from .absentee_rule import absentee_decision
    return absentee_decision(prop_addr, mailing, city, zip_code, state)


def _join(attrs: dict, fields: list[str], *, dedupe: bool = False) -> str:
    """Concatenate the listed attributes into one string.

    `dedupe` drops a repeated part (case-insensitively) — used for the OWNER
    join, where most rolls set the taxpayer/second-owner column to the SAME
    string as the owner column and a blind join produced doubled names like
    'YOUNG WILLIE YOUNG WILLIE'."""
    parts = [str(attrs.get(f)).strip() for f in fields if attrs.get(f) not in (None, "", " ")]
    parts = [p for p in parts if p and p.lower() != "none"]
    if dedupe:
        seen: set[str] = set()
        kept: list[str] = []
        for p in parts:
            k = re.sub(r"\s+", " ", p).strip().lower()
            if k not in seen:
                seen.add(k)
                kept.append(p)
        parts = kept
    return " ".join(parts).strip()


async def _query_page(http: httpx.AsyncClient, base: str, where: str, out_fields: str = "*",
                      count: int = 25, offset: int = 0,
                      order_by: str = "") -> tuple[list[dict], bool]:
    """One /query call -> (attribute rows, server's exceededTransferLimit).

    2026-11-16: wrapped the GET in AsyncRetrying (same shape as
    nc_heir_estate_parcels.py's own `_value_field` retry, added 2026-10-17 for
    exactly this reason). Before this, a bare transient httpx.ReadTimeout/
    TransportError on THIS call -- the actual feature fetch, not just a schema
    probe -- fell straight into the blanket `except Exception: return [], False`
    below, which is already documented (see that except's own comment) as
    "the same shape as a genuine zero-match query": indistinguishable from a
    county that really has zero matching parcels. Live-confirmed while auditing
    the gap_matrix-flagged NC statewide-fallback counties Columbus/Alexander:
    the IDENTICAL unmodified call against NC OneMap for Columbus returned 0
    rows on one run and 400 real rows (incl. a genuine "PERSELL S F (HEIRS)"
    decedent parcel) on an immediate re-run minutes later with no code change
    at all -- a transient blip, not a real zero. `johnston_delinquent_tax_
    crosswalk.py`'s own `_crosswalk_one` already found and worked around this
    SAME shape locally (its own 2026-10-20 note: a `httpx.ReadTimeout` on one
    call, 2 real hits on an immediate retry) by retrying at ITS call site --
    but every OTHER caller of `_query`/`_query_page` (nc_heir_estate_parcels.py's
    88-county NC OneMap statewide fallback chief among them, all sharing this
    one throttled host) stayed exposed. Fixing it HERE instead covers every
    caller at once rather than requiring each one to rediscover and re-patch
    the same bug locally. Retried ONLY transport/timeout errors (never a real
    bad status or parse failure, and never just because a query came back
    empty) so a genuine zero-match county still costs nothing extra.
    """
    url = base.rstrip("/") + "/query"
    params = {"where": where, "outFields": out_fields, "returnGeometry": "false",
              "resultRecordCount": str(count), "f": "json"}
    if offset:
        params["resultOffset"] = str(offset)
    # Several of these layers are TABLES with objectIdField=null (Oconee
    # CitizenServe/5, Pickens, Anderson). ArcGIS will not page deterministically
    # without an explicit sort, so pass one whenever we page.
    if order_by:
        params["orderByFields"] = order_by
    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type(
                (httpx.TransportError, httpx.TimeoutException, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                r = await http.get(url, params=params, timeout=20.0)
        if r.status_code != 200:
            return [], False
        data = r.json()
        # ArcGIS reports failure as HTTP 200 + an "error" body (e.g. SCDOT's
        # "Token Required", code 499) -- status alone can't see it, and until
        # this check existed HERE, every layer this module queries could go
        # dark with no signal: an error body has no "features" key, so
        # `.get("features") or []` silently returned an empty list, identical
        # in shape to a genuine zero-match query. Verified live 2026-09-14:
        # SCDOT was returning Token Required on every request while
        # scdot_walled() reported False all run, because nothing in THIS
        # module's own request path ever called mark_host_walled() -- the
        # flag only got set when some OTHER enricher (enrichment_parcel_from_geo)
        # happened to run first in the same process. Marking it here makes
        # the breaker correct regardless of run order, and turns "silently
        # resolved to nothing" into a loggable, one-time, visible wall.
        if is_token_error(data):
            mark_host_walled(base, reason="ArcGIS token/auth error")
            return [], False
        rows = [f.get("attributes", {}) for f in (data.get("features") or [])]
        return rows, bool(data.get("exceededTransferLimit"))
    except Exception:
        return [], False


async def _query(http: httpx.AsyncClient, base: str, where: str, out_fields: str = "*",
                 count: int = 25) -> list[dict]:
    rows, _ = await _query_page(http, base, where, out_fields, count)
    return rows


# 2026-08-03: the situs street-name query was capped at ONE page of 25 rows, which
# silently truncated every match in a real county. Measured live: the broad
# street-word LIKE this matcher fires returns 44-900 rows on these layers
# (Pickens LOCADD '%MOOREFIELD%'=324, '%MEADOW%'=261; Anderson PHYS_ADDR
# '%SHORE%'=900, '%SHIRLEY%'=252), so the correct parcel was usually past row 25
# and the lead resolved to nothing. We now page through the candidates
# (resultOffset + resultRecordCount, sorted so paging is stable) up to a cap.
_SITUS_PAGE = 500       # <= every configured layer's maxRecordCount (1000/2000)
_SITUS_SCAN_CAP = 1500  # hard ceiling: one lead never costs more than 3 requests


#: Field-name shapes we must never request, whatever a spec or a county layer offers.
#: Belt-and-braces with _spec_out_fields(): even a hand-written out_fields is filtered.
_FORBIDDEN_FIELD = re.compile(
    r"ssn|social_?sec|drivers?_?lic|dl_?num|tcdlc|date_?of_?birth|\bdob\b|birth_?date"
    r"|poc_?phone|poc_?email|account_?(no|num)|acct_?(no|num)",
    re.I,
)


def _spec_out_fields(spec: dict) -> str:
    """Derive the exact field list a spec needs, so we never send outFields=*.

    Every spec already declares the columns it reads (owner / care_of / mail /
    mail_state / situs / situs_match / parcel / order_by), so the list is
    derivable and no county needs a hand-maintained string. This matters for
    privacy, not tidiness: 14 of 17 counties previously fell through to "*", so
    the day any county layer gains an SSN, DOB or customer-contact column we
    would have started pulling it silently. An explicit spec `out_fields` still
    wins, but is filtered through _FORBIDDEN_FIELD the same way.
    """
    explicit = spec.get("out_fields")
    if explicit and explicit != "*":
        names = [f.strip() for f in str(explicit).split(",") if f.strip()]
    else:
        names = []
        for key in ("owner", "mail", "situs"):
            names += list(spec.get(key) or [])
        for key in ("care_of", "mail_state", "situs_match", "parcel", "alt_parcel", "order_by", "county_field"):
            v = spec.get(key)
            if v:
                names.append(v)
    seen: set[str] = set()
    safe: list[str] = []
    for n in names:
        if n in seen or n == "*" or _FORBIDDEN_FIELD.search(n):
            continue
        seen.add(n)
        safe.append(n)
    # A spec with nothing declared would otherwise become an empty outFields,
    # which ArcGIS treats as "*". Fall back to the parcel key alone.
    return ",".join(safe) or (spec.get("parcel") or "OBJECTID")


async def _scan(http: httpx.AsyncClient, spec: dict, where: str) -> list[dict]:
    """Page a candidate set up to _SITUS_SCAN_CAP rows.

    Stops on the server's exceededTransferLimit=False (or a short/empty page) so
    a full-but-final page doesn't cost an extra round trip per lead."""
    out_fields = _spec_out_fields(spec)
    order_by = spec.get("order_by") or spec.get("parcel", "")
    rows: list[dict] = []
    while len(rows) < _SITUS_SCAN_CAP:
        page, more = await _query_page(http, spec["url"], where, out_fields,
                                       count=_SITUS_PAGE, offset=len(rows),
                                       order_by=order_by)
        if not page:
            break
        rows.extend(page)
        if not more or len(page) < _SITUS_PAGE:
            break
    return rows


# 2026-06-19: generic building-spec extractor. County CAMA/parcel layers that
# expose building attributes (e.g. Spartanburg: LivingArea/YearBuilt/BedRooms/
# FullBaths) can backfill beds/baths/sqft/year — the root unblocker for ARV. We
# match by field-NAME pattern (not per-county hardcoding) so it works on any
# layer that has them, and sanity-check values so junk fields don't leak in.
_SPEC_PATTERNS = {
    # Bare "sq_?ft" (no living/heated/finished/bldg prefix) was added 2026-09-30
    # for Gaston NC's PublicGIS/Parcels layer, which names the column plainly
    # "SQFT" — fully anchored, so it only ever matches a spec whose out_fields
    # explicitly requests a field with exactly that name (see NC:Gaston below).
    "living_sqft": re.compile(r"^(living_?area|heated_?(sq_?ft|area)|tot(al)?_?liv(ing)?(_?area)?|finish(ed)?_?(sq_?ft|area)|gross_?(sq_?ft|living)|bldg_?sq_?ft|heatedsqft|sqft_?heated|heated_?sf|sq_?ft)$", re.I),
    # Bare "year_?blt" (no "act(ual)" prefix) added 2026-09-30 for Gaston NC's
    # YEARBLT column — a common Esri CAMA abbreviation the old alternatives missed.
    "year_built": re.compile(r"^(year_?built|yr_?built|act(ual)?_?year_?bl?t|yearbuilt|eff(ective)?_?year_?built|year_?blt)$", re.I),
    "bedrooms":   re.compile(r"^(bed_?rooms?|beds|no_?(of_?)?bed(room)?s?|num_?bed(room)?s?)$", re.I),
    "bathrooms":  re.compile(r"^(full_?baths?|bath_?rooms?|baths|no_?(of_?)?baths?|num_?baths?)$", re.I),
}
def _extract_specs(attrs: dict) -> dict:
    out: dict = {}
    half = None
    for k, v in (attrs or {}).items():
        if (k or "").lower() in ("halfbaths", "half_baths") and v not in (None, "", 0, "0"):
            try: half = float(str(v).replace(",", ""))
            except (ValueError, TypeError): pass
    for field, pat in _SPEC_PATTERNS.items():
        for k, v in (attrs or {}).items():
            if pat.match(k or "") and v not in (None, "", 0, "0"):
                try: fv = float(str(v).replace(",", ""))
                except (ValueError, TypeError): continue
                if field == "living_sqft" and not (200 <= fv <= 30000): continue
                if field == "year_built" and not (1800 <= fv <= 2030): continue
                if field in ("bedrooms", "bathrooms") and not (0 < fv <= 25): continue
                if field == "bathrooms" and half and 0 < half <= 10:
                    fv += 0.5 * half   # combine full + half baths
                out[field] = fv
                break
    return out


# 2026-06-21: county appraised/market value extractor. Most county CAMA layers
# expose the total property valuation (the root unblocker for the proxy-ARV in
# valuation/calc.py, which reads tax_value × 1.25). Field names vary wildly, so
# we try priority-ordered patterns for a single TOTAL value, then fall back to
# summing land + improvement. Land-only fields and SC's "Assessment" class
# string ("4% OO RES IM") are deliberately NOT used as the value.
_VALUE_PRIORITY = [
    re.compile(r"^(total_?market_?value|market_?value|mrkt_?value)$", re.I),           # Buncombe TotalMarketValue; Anderson/SCDOT MRKT_VALUE
    re.compile(r"^(appraised_?value|apprval|appr_?val)$", re.I),                       # Buncombe AppraisedValue
    re.compile(r"^(total_?tax_?value|cost_?total_?value|total_?value|totval|totalvalue|parval|present_?val|presentval)$", re.I),  # Polk/Henderson/Lincoln/Gaston + NC OneMap parval/presentval
    re.compile(r"^(assessed_?value|assessed_?v|taxvalue|tax_?value)$", re.I),          # Transylvania ASSESSED_V, Buncombe TaxValue
    re.compile(r"^(apr_?tot_?val|aprtotval|appr_?tot_?val|appraised_?total_?value)$", re.I),  # York SC AprTotVal
    re.compile(r"^(tax_?tot_?val|taxtotval)$", re.I),                                  # York SC TaxTotVal
]
_LAND_PAT = re.compile(r"^(land_?value|landval)$", re.I)
_IMPROV_PAT = re.compile(r"^(improvement_?value|improv_?value|improvval|bldg_?value|building_?value|building_?v)$", re.I)


def _num_value(v) -> Optional[float]:
    try:
        f = float(str(v).replace(",", "").replace("$", "").strip())
    except (ValueError, TypeError):
        return None
    return f if 1000 <= f <= 50_000_000 else None  # reject 0/exempt + absurd


def _extract_value(attrs: dict) -> Optional[float]:
    """Total appraised/market property value, or None."""
    if not attrs:
        return None
    for pat in _VALUE_PRIORITY:
        for k, v in attrs.items():
            if pat.match(k or ""):
                n = _num_value(v)
                if n:
                    return n
    # Last resort: land + improvement components summed (e.g. McDowell).
    land = improv = None
    for k, v in attrs.items():
        if _LAND_PAT.match(k or ""):
            land = _num_value(v) or land
        if _IMPROV_PAT.match(k or ""):
            improv = _num_value(v) or improv
    if land or improv:
        s = (land or 0) + (improv or 0)
        return s if s >= 1000 else None


# 2026-06-22: county CAMA distress signals (the "D" ask — ROD-adjacent data via a
# clean ArcGIS layer instead of the broken Spartanburg deeds portal). Pattern-
# matched so any CAMA layer carrying these fields benefits (Spartanburg's
# Parcel_and_CAMA layer has them all). Conservative: only KNOWN poor-condition
# codes flag distress, and owner-occupancy is only asserted on an explicit
# homestead marker (blank is the majority, so blank != absentee).
_HOMESTEAD_PAT = re.compile(r"^(homestead.*|hmstd.*|owner_?occ.*|oo_?flag)$", re.I)
_CONDITION_PAT = re.compile(r"^(condition.*|cond_?cd|cond_?code|bldg_?cond.*|cdu)$", re.I)
_SALEDATE_PAT = re.compile(r"^(sale_?date|saledate|last_?sale_?date|deed_?date|transfer_?date|date_?sold|datesold)$", re.I)
_SALEAMT_PAT = re.compile(r"^(sale_?amt|sale_?amount|saleamount|sale_?price|saleprice|last_?sale_?(amount|price))$", re.I)
_DEEDBOOK_PAT = re.compile(r"^(deed_?book|deedbook|transfer_?book|transferbook)$", re.I)
_DEEDPAGE_PAT = re.compile(r"^(deed_?page|deedpage|transfer_?page|transferpage)$", re.I)
_PREVOWNER_PAT = re.compile(r"^(previous_?ow.*|prev_?ow.*|prior_?ow.*|former_?ow.*)$", re.I)

_POOR_CONDITION = {"PR", "VP", "DL", "UN", "POOR", "VERY POOR", "DILAPIDATED",
                   "UNSOUND", "UNSAFE", "BAD"}
_OWNER_OCC_VALUES = {"H", "Y", "YES", "1", "HS", "HX", "TRUE", "OO"}


def _first_match(attrs: dict, pat) -> Optional[str]:
    for k, v in (attrs or {}).items():
        if pat.match(k or "") and v not in (None, "", " "):
            return str(v).strip()
    return None


def _extract_distress(attrs: dict) -> dict:
    """ROD-adjacent distress signals from a CAMA parcel record (or {})."""
    if not attrs:
        return {}
    out: dict = {}
    hs = _first_match(attrs, _HOMESTEAD_PAT)
    if hs is not None and hs.upper() in _OWNER_OCC_VALUES:
        out["owner_occupied"] = True   # authoritative: suppress false absentee
    cond = _first_match(attrs, _CONDITION_PAT)
    if cond:
        out["condition_code"] = cond
        if cond.upper() in _POOR_CONDITION:
            out["condition_distressed"] = True
    sd = _first_match(attrs, _SALEDATE_PAT)
    if sd:
        out["last_sale_date"] = sd
    sa = _first_match(attrs, _SALEAMT_PAT)
    if sa:
        try:
            amt = float(str(sa).replace(",", "").replace("$", ""))
            if amt > 0:
                out["last_sale_amount"] = amt
                if amt < 1000:   # nominal/quitclaim consideration (informational)
                    out["nominal_transfer"] = True
        except (ValueError, TypeError):
            pass
    book, page = _first_match(attrs, _DEEDBOOK_PAT), _first_match(attrs, _DEEDPAGE_PAT)
    if book and page:
        out["deed_ref"] = f"{book}/{page}"
    prev = _first_match(attrs, _PREVOWNER_PAT)
    if prev:
        out["previous_owner"] = prev
    return out
    return None


# NC OneMap statewide parcel FeatureService — one consistent owner+mailing+value
# (parval) schema across ALL 100 NC counties. Used as a per-county FALLBACK for
# NC listings the county-specific layer didn't resolve, and for counties whose
# own layer has no value field (e.g. Mitchell). MUST be county-filtered (it's
# statewide, so a street-name match would otherwise hit another county's parcel).
NC_ONEMAP = {
    "url": "https://services.nconemap.gov/secure/rest/services/NC1Map_Parcels/FeatureServer/1",
    "owner": ["ownname", "ownname2"],
    "mail": ["mailadd", "munit", "mcity", "mstate", "mzip"], "mail_state": "mstate",
    "situs": ["siteadd"], "parcel": "parno", "alt_parcel": "altparno", "county_field": "cntyname",
    "source_label": "nc_onemap",
}

# SCDOT statewide SC_Parcels MapServer — one owner+mailing+value schema for ALL
# 46 SC counties, on a per-county layer index. Verified live 2026-06-25: every
# layer exposes OWNER / OWNER_ADDR / CITY / ZIPCODE / PHYS_ADDR (situs) /
# MRKT_VALUE, keyed on a digits-only TMS. Used as the SC analogue of NC OneMap:
# the contactability path for SC counties with NO dedicated COUNTY_GIS layer
# (Anderson, Greenville, Beaufort, Cherokee, York, Lexington, Richland, …) and a
# value/owner fallback for covered SC counties that didn't resolve. CITY here is
# "CITY  STATE" (e.g. "ANDERSON  SC") so we derive mail_state from its suffix.
SCDOT_SC_BASE = "https://smpesri.scdot.org/arcgis/rest/services/GISMapping/SC_Parcels/MapServer"
SCDOT_SC_LAYER: dict[str, int] = {
    "Abbeville": 1, "Aiken": 2, "Allendale": 3, "Anderson": 4, "Bamberg": 5,
    "Barnwell": 6, "Beaufort": 7, "Berkeley": 8, "Calhoun": 9, "Charleston": 10,
    "Cherokee": 11, "Chester": 12, "Chesterfield": 13, "Clarendon": 14, "Colleton": 15,
    "Darlington": 16, "Dillon": 17, "Dorchester": 18, "Edgefield": 19, "Fairfield": 20,
    "Florence": 21, "Georgetown": 22, "Greenville": 23, "Greenwood": 24, "Hampton": 25,
    "Horry": 26, "Jasper": 27, "Kershaw": 28, "Lancaster": 29, "Laurens": 30,
    "Lee": 31, "Lexington": 32, "Marion": 33, "Marlboro": 34, "McCormick": 35,
    "Newberry": 36, "Oconee": 37, "Orangeburg": 38, "Pickens": 39, "Richland": 40,
    "Saluda": 41, "Spartanburg": 42, "Sumter": 43, "Union": 44, "Williamsburg": 45,
    "York": 46,
}


def _scdot_spec(county: str) -> Optional[dict]:
    """Build an owner_mailing spec for the SCDOT statewide layer of `county`."""
    layer = SCDOT_SC_LAYER.get((county or "").strip().title())
    if layer is None:
        return None
    return {
        "url": f"{SCDOT_SC_BASE}/{layer}",
        "owner": ["OWNER"],
        "mail": ["OWNER_ADDR", "CITY", "ZIPCODE"],  # CITY already carries "  SC"
        "situs": ["PHYS_ADDR"], "parcel": "TMS",
        "source_label": "scdot_sc",
    }

_STREET_STOPWORDS = ("rd", "dr", "st", "ln", "ave", "ct", "way", "cir",
                     "blvd", "pl", "trl", "hwy", "pkwy", "n", "s", "e", "w")


def _county_clause(spec: dict, li: Listing) -> str:
    """Extra WHERE clauses: pin a statewide layer to the listing's county, and
    apply any per-layer row filter (`where_suffix`, e.g. Spartanburg's
    CardNumber=1, which keeps card-level layers from returning duplicate cards)."""
    cf = spec.get("county_field")
    cty = (li.county or "").strip()
    out = f" AND UPPER({cf})='{cty.upper()}'" if cf and cty else ""
    if spec.get("where_suffix"):
        out += f" AND {spec['where_suffix']}"
    return out


def _stamp_match(row: dict, field: str, value: Any) -> dict:
    """Record which field actually resolved this match (a COUNTY_GIS spec's primary
    `parcel` field, its `alt_parcel` field, or `"situs"`) and the value it matched on,
    under a key no real ArcGIS layer uses. Without this, _build_result's `parcel_id`
    always reports the PRIMARY field's value regardless of which path matched (by
    design -- see _build_result), which makes an alt-field or situs match look like a
    mismatch against li.parcel_id to anything auditing stored board state after the
    fact (2026-12-23: this is exactly why Spartanburg/NC-OneMap altparno rows showed
    up as ~29,485 apparent "wrong parcel" hits in a board-wide audit -- all legitimate
    alt-field matches, confirmed live, but with no stored field recording that)."""
    row["_matched_via"] = {"field": field, "value": value}
    return row


async def _match_attrs(http: httpx.AsyncClient, li: Listing, spec: dict) -> Optional[dict]:
    """Find the parcel record for a listing in one GIS layer (parcel match,
    then situs street-name match), county-filtered when the layer is statewide."""
    cc = _county_clause(spec, li)
    # 1) exact parcel match if we already have a parcel id. Try each candidate
    #    format (raw dashed → suffix-trimmed → stripped) because parcel layers
    #    differ on whether they store the TMS/PIN with or without separators.
    #    Also try an alternate-parcel field if the spec declares one (NC OneMap
    #    stores county-format PINs like R01000-005-026-016 in `altparno`, while
    #    `parno` holds the state-internal 3222-93-0565.000 — querying parno alone
    #    missed ~2000+ New Hanover leads whose only parcel_id was the alt format).
    if li.parcel_id:
        parcel_fields = [spec["parcel"]]
        if spec.get("alt_parcel"):
            parcel_fields.append(spec["alt_parcel"])
        cands = _pid_variants(li.parcel_id)
        if spec.get("pid_groups"):
            cands = cands + _dashed_variants(li.parcel_id, spec["pid_groups"])
        # a condominium unit is keyed by its own pinnum, never by the building's pin (condo_units.py)
        unit = spec.get("unit_parcel") and condo_units.unit_pinnum(li.state, li.county, li.parcel_id)
        if unit:
            parcel_fields, cands = [spec["unit_parcel"]], [unit]
        for cand in cands:
            safe = cand.replace("'", "''")
            for pf in parcel_fields:
                is_alt = pf != spec["parcel"] if unit is None else False
                rows = await _query(http, spec["url"], f"{pf} LIKE '%{safe}%'{cc}",
                                    _spec_out_fields(spec), count=50 if is_alt else 25)
                if not rows:
                    continue
                if is_alt:
                    # `pf` here is an alt_parcel field (New Hanover's altparno,
                    # Spartanburg's GISParcelNumber) — NOT guaranteed unique the
                    # way the primary `parcel` field is. Spartanburg's own
                    # CAMA_SOURCES comment: "GISParcelNumber is NOT unique
                    # (condos share a polygon)". Live-confirmed 2026-12-15:
                    # 29/1,767 real distinct GISParcelNumber values collide
                    # across >1 MAPNUMBER (condo/subdivided-lot clusters, up to
                    # 15-way). Unlike condition/grade/year (a building-level
                    # fact, safe even when ambiguous — see
                    # enrichment_cama_condition.py's fallback_pin_field), owner
                    # name and mailing address are per-UNIT facts: guessing
                    # wrong here silently puts the WRONG PERSON'S name/address
                    # on a lead, worse than leaving the cell empty. Accept the
                    # alt-field match only when every row the LIKE query
                    # returned agrees on the SAME primary parcel value.
                    #
                    # SAME GAP as the primary path had (2026-12-23 sweep, found
                    # while confirming the Burke fix covers the whole module):
                    # `distinct_primary` only checks that the returned rows
                    # AGREE with each other -- it never confirmed that `pf`
                    # itself actually EQUALS the candidate rather than just
                    # containing it as a substring. A short alt-parcel id could
                    # LIKE-match one unrelated row whose alt field merely
                    # contains it, and "agree" with itself trivially (one row,
                    # one distinct value). Filter to _pid_exact rows FIRST, the
                    # same confirmation the primary field already gets, then
                    # apply the existing agreement check on top of that.
                    exact_alt = [r for r in rows if _pid_exact(cands, r.get(pf))]
                    if not exact_alt:
                        continue
                    distinct_primary = {r.get(spec["parcel"]) for r in exact_alt
                                        if r.get(spec["parcel"]) not in (None, "")}
                    if len(distinct_primary) > 1:
                        continue
                    return _stamp_match(exact_alt[0], pf, exact_alt[0].get(pf))
                # Primary parcel field: the LIKE query above only PROPOSES candidate rows --
                # confirm by exact equality (see _pid_exact) before trusting one. Without
                # this, a short/ambiguous id finds a coincidental substring hit in some
                # unrelated row almost every time (Burke's Record_Number/PIN field-mapping
                # bug, 2026-12-22/23: see the long comment on COUNTY_GIS["NC:Burke"]).
                exact = [r for r in rows if _pid_exact(cands, r.get(pf))]
                if exact:
                    return _stamp_match(exact[0], pf, exact[0].get(pf))
    # 2) else match on situs street address. Query the street-NAME field broadly
    #    (the longest, most distinctive street word) so format differences don't
    #    block the hit, then verify house-number + street client-side.
    if spec.get("situs") and li.street_address:
        m = _NUM_STREET.match(li.street_address)
        if m:
            num = m.group(1)
            words = [w for w in _norm(m.group(2)).split() if w not in _STREET_STOPWORDS]
            if words:
                mfield = spec.get("situs_match", spec["situs"][0])
                key = max(words, key=len)  # most distinctive street word
                rows = await _scan(http, spec,
                                   f"UPPER({mfield}) LIKE '%{key.upper()}%'{cc}")
                # An exact situs match is always preferred over an approximate one
                # ("NEAR 224 X ST" — a neighboring-parcel estimate some GIS layers
                # emit when no parcel sits exactly on the address) when both satisfy
                # the same check: found live (2026-12-22, Columbus NC) a "NEAR 224
                # BATTEN BURNEY LN" record (blank mailing address) outranking the
                # real "224 BATTEN BURNEY LN" record (a complete, exact match)
                # purely because it happened to come first in query order.
                strict_hits, loose_hits = [], []
                for row in rows:
                    rs = _norm(_join(row, spec["situs"]))
                    if _has_house_number(num, rs) and all(w in rs for w in words):
                        strict_hits.append((row, rs))
                    elif _has_house_number(num, rs) and key in rs:
                        loose_hits.append((row, rs))
                for hits in (strict_hits, loose_hits):
                    exact = [row for row, rs in hits if not rs.startswith("near ")]
                    if exact:
                        return _stamp_match(exact[0], "situs", _join(exact[0], spec["situs"]))
                    if hits:
                        return _stamp_match(hits[0][0], "situs", _join(hits[0][0], spec["situs"]))
    return None


def _build_result(li: Listing, spec: dict, attrs: dict) -> Optional[dict]:
    owner = _join(attrs, spec["owner"], dedupe=True)
    if spec.get("care_of") and attrs.get(spec["care_of"]):
        mailing = f"C/O {attrs[spec['care_of']]}, " + _join(attrs, spec["mail"])
    else:
        mailing = _join(attrs, spec["mail"])
    mailing = mailing_repair.repair(_clean_mailing(mailing), li.county, li.state) or ""
    if mailing and not _valid_mailing_street(mailing):
        mailing = None
    situs = _join(attrs, spec["situs"]) if spec.get("situs") else None
    parcel = str(attrs.get(spec["parcel"]) or "").strip() or None
    mail_state = (attrs.get(spec.get("mail_state", "")) or "").strip().upper() if spec.get("mail_state") else None
    # Layers without a discrete state field (e.g. SCDOT, where CITY is
    # "ANDERSON  SC") — recover the 2-letter state from the mailing tail.
    if not mail_state and mailing:
        mail_state = line_state(mailing, li.state, situs or li.street_address)
    value = _extract_value(attrs)
    # Discard only when the matched row carries NOTHING usable. This attrs dict
    # only exists because _match_attrs already found a genuine parcel (by
    # parcel-id LIKE, or a house-number-verified situs match) — so a real situs
    # or a real appraised value on it is useful evidence on its own, not just
    # owner/mailing. This used to be "if not owner and not mailing: return
    # None", which silently threw away every situs+value hit for a county
    # whose owner/mail fields come back empty — whether that's a genuine
    # server-side redaction (SC:Anderson's TAXOWNSTR is always null) or a
    # schema drift that makes the configured field names stop existing (which
    # is exactly what had been happening to SC:Anderson's OWNER/OWNER_ADDR/
    # CITY/ZIPCODE since 2026-08-03: ArcGIS drops an unknown outFields name
    # silently, HTTP 200, instead of erroring). Widened for every county, not
    # just Anderson: for every OTHER spec, a matched row with no owner, no
    # mailing, no situs and no value was already returning None here (the
    # widened clauses are only ever False for them when the old single clause
    # was also False), so this is not a behavior change for a county whose
    # owner-or-mailing gate is doing real work — it only rescues the case this
    # gate used to blanket-discard.
    if not owner and not mailing and not situs and not value:
        return None
    # absentee = owner mails from somewhere other than the property; out_of_state
    # = mails from a different state. Prefer the GIS situs; fall back to the
    # listing's own street address (no-situs counties).
    prop_addr = situs or (li.street_address or None)
    matched_via = attrs.get("_matched_via") if isinstance(attrs, dict) else None
    return {"owner": owner or None, "mailing": mailing or None, "situs": situs,
            "parcel_id": parcel, "mail_state": mail_state or None,
            "absentee": _is_absentee(prop_addr, mailing, getattr(li, "city", None), getattr(li, "zip_code", None), getattr(li, "state", None)),
            "out_of_state": bool(mail_state and li.state and mail_state != li.state),
            "source": spec.get("source_label", "county_gis"),
            # Which field actually resolved the match (spec["parcel"], spec["alt_parcel"],
            # or "situs") and the value matched on -- "parcel_id" above is ALWAYS
            # spec["parcel"]'s own value regardless of which path matched, so a row
            # resolved via alt_parcel or situs can legitimately show a "parcel_id" that
            # disagrees with li.parcel_id; these two fields are what makes that
            # auditable from stored board state alone, without re-deriving it from code
            # (see _stamp_match's docstring).
            "matched_field": matched_via.get("field") if matched_via else None,
            "matched_field_value": matched_via.get("value") if matched_via else None,
            "_specs": _extract_specs(attrs), "_value": value,
            "_distress": _extract_distress(attrs)}


def _county_key(li: Listing) -> str:
    """COUNTY_GIS lookup key. `.title()` mangles intercaps ('mcdowell' →
    'Mcdowell' ≠ 'McDowell'), so normalize a small set of known intercap
    county names before keying."""
    cty = (li.county or "").strip().title()
    cty = {"Mcdowell": "McDowell", "Mccormick": "McCormick",
           "Mcduffie": "McDuffie", "Mcdowel": "McDowell"}.get(cty, cty)
    return f"{li.state}:{cty}"


# --- local bulk assessor rolls (Spartanburg + Anderson) --------------------------
# The two biggest SC mailing gaps publish their FULL county roll for free
# (sc_parcel_mailing). Reading the cached table first is exact-key, offline and
# ~1000x cheaper than a per-lead ArcGIS LIKE, and it is the ONLY path that covers
# Anderson county-wide (SCDOT statewide is now token-walled).
_BULK_COUNTIES: Optional[set[tuple[str, str]]] = None


def _bulk_counties() -> set[tuple[str, str]]:
    global _BULK_COUNTIES
    if _BULK_COUNTIES is None:
        try:
            from . import sc_parcel_mailing as _pm
            _BULK_COUNTIES = _pm.covered_counties()
        except Exception:  # noqa: BLE001 — table absent/unreadable: fall through to live GIS
            _BULK_COUNTIES = set()
    return _BULK_COUNTIES


def _from_bulk_roll(li: Listing) -> Optional[dict]:
    key = (li.state or "", (li.county or "").strip().title())
    if key not in _bulk_counties():
        return None
    from . import sc_parcel_mailing as _pm
    rec = _pm.lookup(key[0], key[1], parcel_id=li.parcel_id,
                     street_address=li.street_address, zip_code=li.zip_code)
    if not rec:
        return None
    mailing = rec.get("mailing") or None
    owner = rec.get("owner") or rec.get("taxpayer") or None
    if not owner and not mailing:
        return None
    situs = rec.get("situs_street") or rec.get("situs") or None
    mail_state = (rec.get("mail_state") or "").strip().upper() or None
    prop_addr = situs or (li.street_address or None)
    specs = {k: v for k, v in (("living_sqft", rec.get("living_sqft")),
                               ("year_built", rec.get("year_built")),
                               ("bedrooms", rec.get("beds")),
                               ("bathrooms", rec.get("baths"))) if v}
    distress = {k: v for k, v in (("condition_code", rec.get("condition_code")),
                                  ("last_sale_date", rec.get("sale_date")),
                                  ("last_sale_amount", rec.get("sale_amount")),
                                  ("deed_ref", rec.get("deed_ref")),
                                  ("previous_owner", rec.get("prev_owner"))) if v}
    if rec.get("condition_distressed"):
        distress["condition_distressed"] = True
    return {"owner": owner, "mailing": mailing, "situs": situs,
            "parcel_id": rec.get("parcel_raw") or rec.get("parcel_key") or None,
            "mail_state": mail_state,
            "absentee": _is_absentee(prop_addr, mailing, getattr(li, "city", None), getattr(li, "zip_code", None), getattr(li, "state", None)),
            "out_of_state": bool(mail_state and li.state and mail_state != li.state),
            "source": "sc_assessor_roll",
            "_specs": specs, "_value": rec.get("market_value"), "_distress": distress}


async def _resolve_one(http: httpx.AsyncClient, li: Listing) -> Optional[dict]:
    # NO-SITUS GATE: a NO_SITUS_SOURCES row with no real street_address has
    # nothing of its own to bind ANY match to (parcel-id LIKE, situs, or the
    # bulk roll's address-keyed lookup) -- skip the row entirely rather than
    # attach a plausible-looking but unrelated owner/mailing. See the import
    # comment above for why (and enrichment_gis_attrs.NO_SITUS_SOURCES's own
    # docstring for the registries this covers).
    if li.source in NO_SITUS_SOURCES and not _is_valid_street_address(li.street_address):
        return None
    # 0) local bulk assessor roll — offline exact-key hit, no request at all.
    res = _from_bulk_roll(li)
    if res:
        return res
    # 1) county-specific layer (richer — has building specs/CAMA where available)
    res = None
    spec = COUNTY_GIS.get(_county_key(li))
    if spec:
        attrs = await _match_attrs(http, li, spec)
        if attrs:
            res = _build_result(li, spec, attrs)

    if li.state == "NC" and li.county:
        if res is None:
            # 2a) full NC OneMap fallback — county layer didn't resolve at all.
            attrs = await _match_attrs(http, li, NC_ONEMAP)
            if attrs:
                res = _build_result(li, NC_ONEMAP, attrs)
        elif not res.get("_value"):
            # 2b) county layer resolved owner but has NO value field (e.g.
            #     Mitchell) — supplement the value (parval) from NC OneMap.
            attrs = await _match_attrs(http, li, NC_ONEMAP)
            if attrs:
                v = _extract_value(attrs)
                if v:
                    res["_value"] = v
                    res["value_source"] = "nc_onemap"

    if li.state == "SC" and li.county and not scdot_walled():
        sspec = _scdot_spec(li.county)
        if sspec:
            if res is None:
                # 3a) SCDOT statewide SC fallback — the contactability path for
                #     SC counties with no dedicated COUNTY_GIS layer (Anderson,
                #     Greenville, Cherokee, …) and for covered SC counties the
                #     dedicated layer didn't resolve at all. Same owner+
                #     mailing+value shape, keyed on TMS.
                attrs = await _match_attrs(http, li, sspec)
                if attrs:
                    res = _build_result(li, sspec, attrs)
            elif not res.get("mailing"):
                # 3b) the mirror of 2b, for mailing instead of value. Charleston
                # and Beaufort's own public layers resolve owner+situs but were
                # never given a mailing field (verified live 2026-09-14:
                # Charleston's FeatureServer/0 schema is OBJECTID/PID/OWNER/ADDR/
                # Lot_Blk/SUBD/*ServiceArea — no mailing column exists on it at
                # all). Before this, `res is None` at the top of this block was
                # False the instant the dedicated layer found ANYTHING, so
                # SCDOT's mailing was never even tried for these two counties —
                # 4,843 Charleston + 875 Beaufort rows stuck at ~0% mailing
                # despite a statewide source that carries exactly this field.
                attrs = await _match_attrs(http, li, sspec)
                if attrs:
                    supplement = _build_result(li, sspec, attrs)
                    if supplement and supplement.get("mailing"):
                        res["mailing"] = supplement["mailing"]
                        res["mail_state"] = supplement.get("mail_state") or res.get("mail_state")
                        res["absentee"] = supplement.get("absentee", res.get("absentee"))
                        res["out_of_state"] = supplement.get("out_of_state", res.get("out_of_state"))
                        res["mailing_source"] = "scdot_sc"
    return res


def is_reachable(li: Listing) -> bool:
    """Dedicated county layer, OR an NC OneMap / SCDOT statewide fallback.

    Pulled out of enrich_owner_mailing() as a top-level function (2026-10-01,
    docs/HANDOFF.md memory-profile-fix item) so patch_owner_mailing.py's bounded
    streaming pass can reuse this EXACT targeting predicate against a cheap
    per-row dict/light-Listing check -- instead of re-deriving the same logic a
    second time, which would risk silently drifting out of sync with this
    function the next time a county is added here. Same reuse-not-duplicate
    pattern lrcpwa_refresh.py's _is_parcel_target()/_is_photo_target() already
    use against enrichment_lrcpwa_parcel._county()/
    enrichment_lrcpwa_photo._worth_photo()/_has_image()."""
    if _county_key(li) in COUNTY_GIS:
        return True
    if li.state == "NC" and li.county:
        return True  # NC OneMap covers all 100 NC counties
    if li.state == "SC" and not scdot_walled() and _scdot_spec(li.county or "") is not None:
        return True  # SCDOT covers all 46 SC counties (unless the token wall is up)
    return False


def has_mailing(li) -> bool:
    """True if `li` already carries a resolved mailing address.

    owner_mailing is usually a dict but some sources (spartanburg_vacant,
    spartanburg_condemned, spartanburg_delinquent_tax) emit a bare string
    that IS the mailing address. `or {}` can't rescue a truthy str, so an
    unguarded .get() raised AttributeError and killed the whole pass.
    Pulled out of enrich_owner_mailing() for the same reuse reason as
    is_reachable() above."""
    om = (li.raw or {}).get("owner_mailing")
    if isinstance(om, dict):
        return bool(om.get("mailing"))
    return bool(om)


#: Gated out of is_target() entirely -- no owner_mailing attempt at all, not even a
#: parcel-exact one (2026-12-23, operator/parent direction). nc_dam_safety's own
#: ADDR_LINE1/CITY/ZIP/Owner fields are the DAM'S registrant and its mailing address,
#: not a property owner or situs; and where another enricher has since backfilled a
#: plausible-looking li.street_address (typically reverse-geocoded from the dam's own
#: lat/long), that address identifies a point near the dam, not a distressed property
#: of our own -- a situs match against it finds whichever parcel happens to sit there,
#: not the dam's owner and not a real lead's owner. Live-confirmed on 2 Cleveland rows
#: (ids 367697, 367762): both carry a real house-numbered li.street_address and both
#: resolved via situs, each to an unrelated property's current owner. The existing
#: NO_SITUS_SOURCES gate in _resolve_one only blocks this source when street_address is
#: ALREADY invalid -- it does not help once some other enricher fills one in, so this
#: needs its own, unconditional exclusion.
_FULLY_EXCLUDED_SOURCES = frozenset({"counties_generic.state_contamination.nc_dam_safety"})


def is_target(li: Listing) -> bool:
    """The exact `targets` predicate enrich_owner_mailing() filters its working
    set by. A free function (not a closure inside enrich_owner_mailing()) so a
    caller like patch_owner_mailing.py can apply this SAME filter per-row
    during a streaming board pass, before ever building a full list -- see
    this module's is_reachable()/has_mailing() docstrings for why reuse matters
    here over a second hand-written copy."""
    return (is_reachable(li)
            and bool(li.street_address or li.parcel_id)
            and not has_mailing(li)
            and li.source not in _FULLY_EXCLUDED_SOURCES
            # TAX_SALE_OVERAGE: the GIS record at this parcel_id/address
            # describes whoever owns the property NOW, a different person
            # from the overage claimant the listing is about (the claimant
            # lost the parcel AT the tax sale the claim came from). A live
            # GIS resolve here would silently attach a stranger's mailing
            # address under the claimant's name.
            and li.listing_type != ListingType.TAX_SALE_OVERAGE)


#: raw-dict blocks that are owner_mailing-pipeline OUTPUT, not a source's own scraped
#: data -- has_independent_identity() must skip these or it would "confirm" a match
#: against itself.
_PIPELINE_BLOCKS = frozenset({
    "owner_mailing", "owner_mailing_candidates", "owner_name_unverified",
    "skip_trace", "outreach", "crm", "call_ready", "owner_phone", "owner_email",
    "owner_cluster", "owner_name_as_of", "owner_name_source", "owner_of_record_differs",
})
#: field names, anywhere in a source's own raw block, that count as a property address
#: of that source's own -- only when the value itself is house-numbered (_LEADING_DIGIT),
#: since several sources (nc_ust_incidents' "Address", nc_inactive_hazardous's
#: "SITEADDR") carry this key but a facility/highway name on many rows, not a street
#: address on that particular row.
_ADDRESS_FIELD_NAMES = frozenset({
    "address", "situs", "situs_raw", "full_address", "siteaddr", "mailing", "addr_line1",
})
#: Looser than _NUM_STREET on purpose: _NUM_STREET captures a single leading number
#: for query-building (street name extraction) and does not match a ranged house
#: number ("903-915 west union street", a real live nc_ust_incidents value) -- here we
#: only need to tell "has a house number" from "is a facility/highway name", so a bare
#: leading digit is the right (and sufficient) test.
_LEADING_DIGIT = re.compile(r"^\s*\d")


def has_independent_identity(li: Listing) -> bool:
    """True if some block of this row's OWN scraped data (any source block attached to
    this row, not just li.source's -- a kania row that is ALSO a tax-delinquency hit
    carries both) has a non-empty owner-name-shaped field, or a field named like a
    property address whose value is actually house-numbered -- independent evidence a
    GIS match could be checked against.

    This is a PER-ROW, data-driven check, not a per-source whitelist (2026-12-23,
    operator/parent direction, after the original "tank-incident rows / national.distressed"
    framing turned out to describe a property of the DATA, not of the source: some
    nc_ust_incidents rows carry a real house-numbered Address ("903-915 west union
    street"), others carry a facility name ("SOUTH MOUNTAINS ST PARK") -- a source-name
    list would have to treat every row from a source the same way, this doesn't, and it
    needs no update when a new source is added that happens to share the same gap.

    Used to decide whether a SITUS-matched (not parcel-exact-matched) owner_mailing
    result is trustworthy enough to keep live, or should be withheld to
    owner_mailing_candidates instead -- see scripts/owner_mailing_refresh.py."""
    raw = li.raw if isinstance(li.raw, dict) else {}
    for key, block in raw.items():
        if key in _PIPELINE_BLOCKS or not isinstance(block, dict):
            continue
        for field_name, value in block.items():
            if not isinstance(value, str) or not value.strip():
                continue
            fn = field_name.lower()
            if "owner" in fn:
                return True
            if fn in _ADDRESS_FIELD_NAMES and _LEADING_DIGIT.match(value.strip()):
                return True
    return False


async def enrich_owner_mailing(listings: list[Listing], max_concurrency: int = 12) -> dict:
    """Fill owner + mailing + absentee/out-of-state + parcel_id from county GIS.

    Concurrency raised from 4 to 12 — the sequential 4-concurrent pattern caused
    900s+ timeouts on the full board (40K listings). 12 concurrent keeps us well
    under county ArcGIS rate limits while cutting wall time ~3x."""
    targets = [li for li in listings if is_target(li)]
    if not targets:
        return {"queried": 0, "resolved": 0}
    sem = asyncio.Semaphore(max_concurrency)
    counts = {"queried": 0, "resolved": 0, "absentee": 0, "out_of_state": 0}

    # Use the shared throttled client so per-host politeness + connect/pool timeout
    # hardening + BLOCKED classification apply (a raw AsyncClient risked IP bans on
    # bursty county-ArcGIS hosts and skipped the tuned connect timeout).
    async with client(timeout=25.0) as http:
        async def one(li: Listing):
            async with sem:
                counts["queried"] += 1
                res = await _resolve_one(http, li)
            if res:
                if not isinstance(li.raw, dict):
                    li.raw = {}
                # Backfill building specs from the GIS record (where the layer
                # exposes them) — beds/baths/sqft/year, only when missing.
                specs = res.pop("_specs", None) or {}
                if specs.get("living_sqft") and not li.living_sqft:
                    li.living_sqft = specs["living_sqft"]; counts["specs_sqft"] = counts.get("specs_sqft", 0) + 1
                if specs.get("year_built") and not li.year_built:
                    li.year_built = int(specs["year_built"])
                if specs.get("bedrooms") and not li.bedrooms:
                    li.bedrooms = specs["bedrooms"]
                if specs.get("bathrooms") and not li.bathrooms:
                    li.bathrooms = specs["bathrooms"]
                # County total appraised/market value — feeds the proxy-ARV in
                # valuation/calc.py (tax_value × 1.25) and closes the
                # assessed_value gap. Fill all three value fields when missing
                # (for these county appraisal records they are the same total).
                # plausible_value() guards this sink the same way gis_fill.py / apply_gis_attrs
                # already guard theirs — the _value above can come unchecked from the SC bulk
                # assessor-roll lane (_from_bulk_roll's rec.get("market_value")), which carries
                # no bound of its own (only the live-GIS-regex lane's _num_value does). Applying
                # the SAME bound to all three fields here (not a tighter one on assessed_value
                # specifically) is what keeps this safe for SC: the SC-ratio carve-out immediately
                # below already keeps this branch out of SC's assessed_value entirely, so the only
                # assessed_value this can still set is NC's (and SC's own, non-ratio) 1:1 total,
                # exactly as plausible as the market/tax value it is copied from.
                _raw_val = res.pop("_value", None)
                val = plausible_value(float(_raw_val)) if isinstance(_raw_val, (int, float)) \
                    and not isinstance(_raw_val, bool) else None
                if val:
                    if not li.tax_value:
                        li.tax_value = val
                        counts["value_filled"] = counts.get("value_filled", 0) + 1
                    if not li.market_value:
                        li.market_value = val
                    # not in SC (audit 2026-10-09 column_accuracy): an SC assessed value is the
                    # 4% / 6% / 10.5% ratio figure, never the appraisal; copying the appraisal in
                    # made assessed_value == market_value on 2,224 SC rows
                    if not li.assessed_value and str(li.state or "").upper() != "SC":
                        li.assessed_value = val
                # CAMA distress signals (the "D" ask via clean ArcGIS): record
                # them for the operator and feed scoring. Owner-occupancy is
                # authoritative, so it SUPPRESSES a false-positive absentee flag;
                # known poor condition raises the PROPERTY distress signal.
                dist = res.pop("_distress", None) or {}
                if dist:
                    li.raw["cama"] = dist
                    if dist.get("owner_occupied") and res.get("absentee"):
                        res["absentee"] = False
                        counts["owner_occ_suppressed"] = counts.get("owner_occ_suppressed", 0) + 1
                    if dist.get("condition_distressed"):
                        li.raw["distressed"] = True
                        counts["condition_distress"] = counts.get("condition_distress", 0) + 1
                # Never overwrite the lead's own tax-roll owner_name. The parcel
                # record's own owner (this GIS hit) is kept separately, since
                # billing and deed records lag each other -- a mailer must be
                # addressed to the parcel record's owner, not the tax roll's.
                res["name"] = res.get("owner")
                li.raw["owner_mailing"] = res
                record_owner = res.get("owner")
                if record_owner:
                    li.raw["parcel_record_owner"] = {
                        "name": record_owner, "mailing": res.get("mailing"),
                        "source": res.get("source"),
                        "as_of": datetime.now(timezone.utc).date().isoformat(),
                        # when the parcel record itself gives a sale/deed date
                        # (same CAMA dist block above), carry it here too --
                        # a different_surname row is often just "sold since
                        # the tax bill was cut," and the date is the evidence.
                        **({"last_sale_date": dist["last_sale_date"]} if dist.get("last_sale_date") else {}),
                        **({"deed_ref": dist["deed_ref"]} if dist.get("deed_ref") else {}),
                    }
                    differs = owner_of_record_differs(li.owner_name, record_owner)
                    if differs:
                        li.raw["owner_of_record_differs"] = differs
                if res.get("parcel_id") and not li.parcel_id:
                    li.parcel_id = res["parcel_id"]
                counts["resolved"] += 1
                if res.get("absentee"):
                    counts["absentee"] += 1
                if res.get("out_of_state"):
                    counts["out_of_state"] += 1
        await asyncio.gather(*(one(li) for li in targets))
    log.info("owner_mailing.done", **counts, targets=len(targets))
    return counts
