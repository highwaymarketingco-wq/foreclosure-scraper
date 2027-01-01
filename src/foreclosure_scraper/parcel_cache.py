"""Local parcel-layer cache — bulk-download each county's parcel layer ONCE into a
local SQLite table, then enrich board leads by an in-memory JOIN instead of a
per-lead live GIS query. Turns the multi-hour GIS/resolver phase into seconds.

PROVEN 2026-08-14 (Buncombe): 135,180 parcels downloaded in 80s -> 13.5 MB SQLite ->
6,632 board leads joined in 42 ms (vs ~2.7 h of live per-lead queries every run).

Design:
- `PARCEL_LAYERS[county]` = the county's EXACT parcel-layer /query endpoint + the
  join id field + a field map to our schema. Adding a county = one verified line.
  (Only OPEN ArcGIS counties — SCDOT-token / qPublic / Cott counties can't bulk-export.)
- `refresh_county()` paginates the whole layer and VERIFIES completeness
  (downloaded == server returnCountOnly) before replacing the cache file in place —
  so a truncated download is flagged, never silently accepted. Overwrite-in-place =
  constant disk (~10-15 MB/county, ~200-400 MB all counties, no growth, no cleanup).
- `lookup(county, parcel_id)` reads the local table (indexed on a normalized id).
- Refresh weekly (parcels are slow-moving); runs just READ the cache.
"""
from __future__ import annotations

import asyncio
import json
from urllib.parse import quote
import re
import shutil
import sqlite3
from datetime import datetime, timezone
import time
from pathlib import Path
from typing import Optional

import structlog

from . import mailing_repair
from .sensitive_fields import drop_sensitive

log = structlog.get_logger()

CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "data" / "parcel_cache"
_PAGE = 2000

# county -> {url: full .../query endpoint, id: source id field, map: {our_field: src_field}}
# Only counties VERIFIED (count-match + sample join). Extend one line at a time.
def sale_amount(v) -> "float | None":
    """A parcel-cache sale price as a positive float, or None.

    Some counties' caches store the price as display text ("330,000", "$1,200") and
    a few hold a non-number ("DOD"). Writing that text into raw['gis']['last_sale']
    ['amount'] made 588 board rows carry a string where every consumer (flags.py,
    calc.py, the gis_derived plausibility cap) does arithmetic, and crashed
    scripts/recompute_valuation.py (str > int) on 2026-09-20.
    """
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(str(v).replace(",", "").replace("$", "").strip())
    except (ValueError, TypeError):
        return None
    if f != f or f <= 0:
        return None
    return f


PARCEL_LAYERS: dict[str, dict] = {
    "Buncombe": {
        "url": "https://gis.buncombecounty.org/arcgis/rest/services/property_bc_dis/MapServer/1/query",
        # board ids are the 15-digit PIN (pinnum); index pin (10-digit) too for robustness.
        "id_fields": ["pinnum", "pin"],
        # `address` is the SITUS columns. It was "Address", which on this layer is the
        # OWNER'S MAILING street (Address/CityName/State/Zipcode, live 2026-10-06). The
        # live cache never used it -- resolve_layer_cfg() builds Buncombe from NC OneMap
        # (siteadd, verified situs) because this entry publishes no mailing -- but any
        # direct reader of this entry would have cached owners' mailing streets.
        "map": {"owner": "owner",
                "address": ["HouseNumber", "NumberSuffix", "direction", "streetname",
                            "StreetType", "PostDirection"],
                "market_value": "TotalMarketValue",
                "tax_value": "TaxValue", "acreage": "Acreage",
                "sale_price": "SalePrice"},
    },
    # --- NC core footprint (each id_field + field map VERIFIED against a live sample 2026-08-14) ---
    "Rutherford": {  # board parcel_id = the 6-7 digit internal Parcel_Number (NOT the 10-digit PIN)
        # 2026-12-28: the county moved from /arcgis (404) to /server; same field schema.
        "url": "https://gis.rutherfordcountync.gov/server/rest/services/TemplateSite/SearchableLayers/MapServer/1/query",
        "id_fields": ["Parcel_Number", "PIN"],   # PIN added 2026-09-21: 367 board rows carry the 10-digit PIN (data-quality audit)
        "map": {"owner": "Property_Owner", "address": "Physical_Address",
                "market_value": "Total_Property_Value",  # tax_value was Total_Land_Value_Assessed (land only; audit 2026-10-09)
                "acreage": "Acreage", "living_sqft": "Heated_Area",  # Heated_Area = vision-gate sqft
                "land_use": "Land_Class",
                "owner_mailing": ["Owner_Mailing_Address_1", "Owner_Mailing_Address_2", "Owner_Mailing_Address_3", "Owner_Mailing_Address_City",
                                  "Owner_Mailing_Address_State", "Owner_Mailing_Address_Zip"],
                "sale_price": "Sale_Price"},
    },
    "Lincoln": {  # 10-digit PIN; situs is split across STREETNUM + STREETNAME
        # 2026-12-15 HOST MIGRATION: arcgisserver.lincolncountync.gov is fully dead.
        # Replacement: Tax/Server_OperationalSP/MapServer/6 ("Parcels") on the new host --
        # the same layer enrichment_owner_mailing.py (f18aa83b) and enrichment_arcgis.py
        # already migrated to; not the same-named Server_TaxParcelViewerSP service, whose
        # layer 0 is a different table (plat/deed metadata, no owner/value fields). Live-
        # verified against 40 real board PINs: PIN/PARCELID/NAME1/STREETNAME/TOTALVALUE all
        # 40/40, STREETNUM 19/40 and ACRE 28/40 (real variation, e.g. a street with no house
        # number), matching this file's existing "every non-empty field is a candidate"
        # convention. MAINAREASQFT and SALEPRICE are 0/40 on this layer -- the county's own
        # tax-roll table simply doesn't carry them (likely tracked in a separate CAMA/
        # revaluation service this migration hasn't located yet); living_sqft and sale_price
        # will stay empty for Lincoln same as before the fix, not a regression from this URL
        # swap. The other 5 of 7 mapped fields go from zero coverage to fully live.
        "url": "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/MapServer/6/query",
        # leads with addresses carry the 10-digit PIN; address-less leads carry the internal PARCELID
        "id_fields": ["PIN", "PARCELID"],
        "map": {"owner": "NAME1", "address": ["STREETNUM", "STREETNAME"],
                "market_value": "TOTALVALUE", "acreage": "ACRE", "living_sqft": "MAINAREASQFT",
                "sale_price": "SALEPRICE"},
    },
    "Henderson": {  # 10-digit PIN
        "url": "https://gisweb.hendersoncountync.gov/arcgis/rest/services/Parcels/FeatureServer/0/query",
        "id_fields": ["PIN", "PARCEL_PK"],   # address-less leads carry the internal PARCEL_PK
        "map": {"owner": "PROPERTY_OWNER", "address": "LOCATION_ADDR",
                "market_value": "TOTAL_PROP_VALUE", "acreage": "ACREAGE", "living_sqft": "HEATED_AREA",
                "land_use": "LAND_CLASS",
                "owner_mailing": ["OWNER_MAIL_1", "OWNER_MAIL_2", "OWNER_MAIL_3", "OWNER_MAIL_CITY"],
                "sale_price": "PKG_SALE_PRICE"},
    },
    "Burke": {  # 10-digit PIN
        "url": "https://gis.burkenc.org/arcgis/rest/services/ProdParcelViewFC/MapServer/0/query",
        "id_fields": ["PIN"],
        "map": {"owner": "PROPERTY_OWNER", "address": "LOCATION_ADDR",
                "market_value": "TOTAL_PROP_VALUE", "acreage": "ACREAGE", "living_sqft": "HEATED_AREA",
                "land_use": "LAND_CLASS",
                "owner_mailing": ["OWNER_MAIL_1", "OWNER_MAIL_2", "OWNER_MAIL_3", "OWNER_MAIL_CITY"],
                "sale_price": "PKG_SALE_PRICE"},
    },
    "McDowell": {  # 12-digit parno/altparno
        "url": "https://services9.arcgis.com/ETP7IuCigkUz7iI9/arcgis/rest/services/McDowell_Parcels/FeatureServer/0/query",
        "id_fields": ["parno", "altparno"],
        "map": {"owner": "ownname", "address": "siteadd", "market_value": "parval",
                "acreage": "gisacres",  # tax_value was landval (land only; audit 2026-10-09)
                "owner_mailing": ["mailadd", "mcity", "mstate", "mzip"]},
    },
    "Cleveland": {  # internal 5-digit PID appears as COUNTY_PID/GIS_PID/LOCATE_PID
        "url": "https://gis.clevelandcounty.com/arcgis/rest/services/Basemap/Parcels/MapServer/0/query",
        "id_fields": ["COUNTY_PID", "GIS_PID", "LOCATE_PID"],
        "map": {"owner": "COUNTY_OWNER_1", "address": "LOCATE_ADDRESS",
                "market_value": "COUNTY_TOTAL_VALUE", "acreage": "COUNTY_ACRES",
                "owner_mailing": "COUNTY_MAILING_ADDRESS"},
    },
    # --- 2026-11-06: Hoke County NC (gap_matrix heir_estate breadth check). The county's own
    # ArcGIS Server (maps.hokecounty.org/server/..., not /arcgis/rest/...) hosts a single open
    # "Parcels" MapServer layer, no token, maxRecordCount 1000 -- _download_rows already pages
    # by the actual row count returned, so the lower-than-default page cap needs no override.
    # 29,570 parcels verified live via returnCountOnly. OWNER_NAME retitles decedent parcels
    # exactly like every other county's roll ("MCKOY, LEE ETTA HEIRS", "MCLEAN, DICKSON ESTATE",
    # "MCRAE, WILLIE (HEIRS)" all live-sampled); a raw `OWNER_NAME LIKE '%ESTATE%' OR LIKE
    # '%HEIR%'` came back 387 (before the shared _is_decedent/_excluded_row refinement -- one
    # live sample already shows a "LIFE ESTATE" row the existing _EXCLUDE tuple correctly drops).
    # OWNER_NA_1 is a second owner/heir line ("C/O KENDRICK THOMAS", co-owner shares) -- same
    # multi-owner convention as Georgetown's Owner1/Owner2. MAILING_AD/MAILING__1/CITY/
    # STATE_OR_C/ZIP_CODE is a full, separate owner-mailing block (confirmed diverging from situs
    # on absentee-heir rows). No land_use/property-type field exists on this layer -- vacant_lot
    # is not attempted here. NOTE: this entry feeds the general parcel_cache fast path (owner/
    # mailing/value/acreage via enrichment_gis_attrs.py), but the gap_matrix heir_estate COLUMN
    # itself is populated by a SEPARATE mechanism for NC (nc_heir_estate_parcels.py, which reads
    # enrichment_owner_mailing.COUNTY_GIS, not this PARCEL_LAYERS dict -- no NC analogue of
    # sc_heir_estate_parcel_cache.py exists yet). Hoke already falls under that scraper's
    # NC_STATEWIDE_FALLBACK_COUNTIES (queried live against NC OneMap), so whether real
    # heir_estate rows land for Hoke right now depends on that fallback's own yield, not on this
    # cache entry -- unaudited here, flagged for the owner rather than assumed either way.
    "Hoke": {
        "url": "https://maps.hokecounty.org/server/rest/services/Parcels/MapServer/0/query",
        "id_fields": ["TWN_PIN"],
        "map": {"owner": ["OWNER_NAME", "OWNER_NA_1"], "address": "PHY_ADDRES",
                "owner_mailing": ["MAILING_AD", "MAILING__1", "CITY", "STATE_OR_C", "ZIP_CODE"],
                "market_value": "COST_TOTAL", "acreage": "TOTAL_ACRE"},
    },
    # --- SC ---
    "Spartanburg": {
        # board 12-digit id = GISParcelNumber (7102-28-3341.88) with punctuation stripped.
        #
        # CORRECTED 2026-09-13. The previous mapping had `"address": "StreetAddress"` with
        # a comment calling StreetAddress "clean situs". It is NOT the situs -- it is the
        # OWNER'S MAILING ADDRESS. The situs lives in StreetNumber / StreetName /
        # StreetCommunity / StreetZip.
        #
        # They coincide for owner-occupants and diverge for absentees, so the error hid in
        # the majority case. Measured over a 1,000-parcel sample:
        #     559 (56%) mailing == situs   owner-occupied, no visible harm
        #     441 (44%) mailing != situs   the stored "situs" was the mailing address
        # e.g. 3-22-00-019.04 stored "194 WATERFRONT ROW, PROSPERITY" as the property
        # address; the property is at 251 NEAL RD, SPARTANBURG. One row stored
        # "PO BOX 145, INMAN" as a street address.
        #
        # The damage was worst exactly where it mattered: a wrong situs breaks routing and
        # geocoding, and it silently defeats the absentee test, because comparing the
        # mailing address against itself always reports "not absentee". Spartanburg is the
        # largest footprint county on the board at 10,054 rows.
        "url": "https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0/query",
        "id_fields": ["GISParcelNumber", "PARCELNUMBER", "MAPNUMBER"],
        "map": {"owner": "OwnerName",
                "address": ["StreetNumber", "StreetName", "StreetCommunity"],
                "owner_mailing": ["StreetAddress", "City", "State", "Zip"],
                # audit 2026-10-09 column_accuracy: both were the BUILDING component only
                # (CurrentAppraisedBuildingValue / CurrentTaxableBuildingValue), so a house on
                # 146,000 of land published 238,600 instead of 384,600 and every vacant lot got
                # nothing. The layer publishes land and building separately: sum them.
                "market_value": {"sum": ["CurrentAppraisedLandValue", "CurrentAppraisedBuildingValue"]},
                "land_value": "CurrentAppraisedLandValue",
                "bldg_value": "CurrentAppraisedBuildingValue",
                "tax_value": {"sum": ["CurrentTaxableLandValue", "CurrentTaxableBuildingValue"]},
                "acreage": "Acreage", "living_sqft": "LivingArea",
                "land_use": "LandUse", "sale_price": "SaleAmount"},
    },
    # --- 2026-09-13. York SC. Found by searching the ArcGIS portal for an SC
    # statewide parcel layer: there ISN'T one (RFA publishes only per-county web
    # maps, unlike NC OneMap), but the search surfaced York's own open service.
    # 134,479 parcels, open Query, and it carries the thing the SC counties keep
    # failing to give us: the OWNER'S MAILING ADDRESS. SC contact coverage is
    # 8-18% against NC's 50-89%, and that gap is THE binding constraint.
    #
    # Verified live: every mapped field populated on sampled rows. Situs is
    # PropertyAddress and mailing is MailAddr1/City/State/Zip -- they are
    # SEPARATE fields here, so this layer cannot repeat the Spartanburg
    # situs-was-really-the-mailing-address bug above. Confirmed on a sample:
    # ParcelID 0300301068 mails to 892 CANIPE RD BLACKSBURG, property is at
    # 2020 KISATCHIE DR, LandUseDesc RESIDENTIAL VACANT -- absentee AND vacant.
    # --- 2026-09-13. Colleton SC. Situs + owner + MAILING for 34,382 parcels.
    # No value field on this layer, so it cannot lift the buy-box arithmetic on its
    # own — but mailing drives the absentee flag, which gates HOT, and Colleton's
    # sampled rows are exactly the profile: properties in Walterboro whose owners
    # mail from Lexington KY, Greenbrae CA and Sumter SC.
    #
    # PIN is the dashed form and matches the board's Colleton parcel_ids exactly
    # ("357-09-00-077.000"). The layer space-pads every text column, which is what
    # prompted the strip fix in _map_val above.
    "Colleton": {
        "state": "SC",
        "url": "https://services1.arcgis.com/m0cnLGKdhwao8WvM/arcgis/rest/services/Public_Data/FeatureServer/2/query",
        "id_fields": ["PIN"],
        # land_use added 2026-10-19 (vacant_lot sweep): PropertyClass is a real,
        # human-readable text category -- "VACANT RESIDENTIAL" (313/2000 live
        # sample), "VACANT AGRICULTURAL" (19), "Other Vacant" (2) -- that the
        # existing \b(VACANT|...)\b matcher in enrichment_vacant_landuse.py
        # already catches with NO code change. No improvement_value fallback
        # needed here; this is a direct text match, same shape as Rutherford/
        # Henderson/Burke's land_use, just never mapped on this layer before.
        "map": {"owner": "OwnerName1", "address": "PropertyAddress",
                "owner_mailing": ["OwnerAddress1", "OwnerCity", "OwnerState", "OwnerZip"],
                "acreage": "Acreage", "land_use": "PropertyClass"},
    },
    # --- 2026-09-13. Sumter SC. Found while chasing why the 13,609 new qPayBill
    # leads all ranked D: they carry no value and no mailing address, so the buy-box
    # arithmetic cannot score them. This layer fixes both for Sumter's 3,084 rows.
    #
    # 61,684 parcels, open Query, and it is a FULL record: situs
    # (parcel_address_one) and the owner's MAILING address in separate fields, plus
    # market value, acreage and deed book/page. Sampled rows are textbook absentees
    # — situs 8415 ST JOHNS RD with the owner mailing to COLUMBIA.
    #
    # Board parcel_ids for Sumter are the undashed form ("2241103014"), which is
    # exactly `parid`; `parcel_number` carries the dashed form, so both are indexed.
    "Sumter": {
        "state": "SC",
        "url": "https://gis.sumter-sc.com/server/rest/services/BaseMaps/Sumter_City_County/FeatureServer/7/query",
        "id_fields": ["parid", "parcel_number"],
        # improvement_value (market_value_building), added 2026-10-20 (vacant_lot gap).
        # This layer has NO land_use/property-type field of any kind (confirmed live
        # 2026-10-20 against the layer's own field metadata: 25 fields total, every one
        # an id/owner/address/value/acreage column -- unlike Barnwell/Horry/Aiken, there
        # is no bare-digit DOR code or text category to anchor on at all). It DOES carry
        # both assessed_value_building and market_value_building (also live-confirmed);
        # market_value_building is mapped here, matching the market-value basis already
        # used for Sumter's market_value_total (not the SC 4%/6% assessed-ratio basis).
        # No building-COUNT field exists either (Barnwell's own ground truth, unavailable
        # here), so precision was instead measured against World Imagery satellite tiles
        # cropped tightly to each sampled parcel's own polygon boundary (not just a radius
        # around its centroid, which could catch a neighbor's structure): 5/5 parcels with
        # market_value_building==0 were genuinely wooded/undeveloped with no structure
        # inside the parcel boundary, 5/5 with a nonzero value ($36K-$219K) each showed a
        # real rooftop inside the boundary -- 10/10 clean, no ambiguous case. No property-
        # type field exists to segment precision by (unlike Greenwood's PropType), so this
        # is a single county-wide rule -- see enrichment_vacant_landuse.py's
        # _VALUE_ONLY_NO_LANDUSE for the matching gate (this county has no land_use value
        # at all, so the normal "numeric land_use" gate the other value-only counties rely
        # on cannot apply here).
        "map": {"owner": "owner_name", "address": "parcel_address_one",
                "owner_mailing": ["owner_address_one", "owner_address_two",
                                  "owner_city", "owner_state", "owner_zip"],
                "market_value": "market_value_total",
                "tax_value": "market_value_total",
                "acreage": "deedacre",
                "improvement_value": "market_value_building"},
    },
    # 2026-10-20: Williamsburg SC. NOT an ArcGIS layer -- "url" here is the viewer's
    # own homepage for provenance only; refresh_county() refuses this county (see
    # _WTH_SOURCED below) rather than trying to query it as one. The williamsburgsc.
    # wthgis.com "WTH tgis" viewer (a legacy per-county ASP.NET app, the same platform
    # Chesterfield/Dillon/Kershaw/Marion/Marlboro also run under their own subdomains)
    # exposes no ArcGIS REST service (confirmed live: /arcgis/rest/services,
    # /server/rest/services, /gis/rest/services, /rest/services all 404) -- which is
    # the "no REST" this county was declined for on 2026-09-21 (see the NOT ADDED note
    # above). But its own tgis/getftr.aspx + tgis/custom.aspx search ARE live,
    # scriptable, open HTTP endpoints with no login/CAPTCHA -- see
    # scripts/ingest_williamsburg_wthgis_parcels.py, which builds this county's cache
    # from them (it is NOT refreshed by refresh_county's generic ArcGIS downloader).
    # No land_use/property-type text field exists anywhere in the record (only
    # General/Assessment/History tabs). The Assessment tab DOES carry both a building
    # COUNT (MarketValueBuildings) and a building DOLLAR value
    # (MarketValueBuildingsValue) -- 0/0 and nonzero/nonzero together on every one of 9
    # live samples pulled while scoping this. Only the dollar value is stored
    # (improvement_value, this schema has no count column), matching the exact
    # _VALUE_ONLY_NO_LANDUSE shape already shipped for Sumter above. 8 live satellite
    # spot-checks (World Imagery, cropped to each parcel's own identify-call label
    # point): 6/6 clean on <2-acre parcels (2 improved with a real rooftop at the
    # point, 2 vacant with bare canopy/field); 2 more on 30-93 acre tracts were
    # inconclusive (a single label point cannot confirm or rule out a structure
    # somewhere else on a huge parcel) but not contradicted -- see that script's
    # docstring for the full methodology.
    "Williamsburg": {
        "state": "SC",
        "url": "https://williamsburgsc.wthgis.com/",
        "id_fields": ["MapNumber"],
        "map": {"owner": ["OwnerName", "OwnerName2"],
                "address": ["PropertyAddress1", "PropertyAddress2"],
                "owner_mailing": ["MailingAddress1", "MailingAddress2", "MailingCity",
                                  "MailingState", "MailingZipCode"],
                "market_value": "MarketValueTotalValue",
                "tax_value": "TaxValueTotalValue",
                "acreage": "MarketValueAcres",
                "improvement_value": "MarketValueBuildingsValue",
                "sale_price": "SalePrice",
                "sale_date": "SaleDate"},
    },
    "York": {  # 10-digit TMS, no punctuation (ParcelID == TAXMAPID)
        "state": "SC",
        "url": "https://services1.arcgis.com/2AGLxyiJoNiVHKwq/arcgis/rest/services/Parcels/FeatureServer/0/query",
        "id_fields": ["ParcelID", "TAXMAPID", "AprAccNum"],
        "map": {"owner": "Owner1", "address": "PropertyAddress",
                "owner_mailing": ["MailAddr1", "MailCity", "MailState", "MailZip"],
                "market_value": "AprTotVal", "tax_value": "TaxTotVal",
                "acreage": "deededacres", "living_sqft": "FinishedSQFT",
                "land_use": "LandUseDesc", "sale_price": "SalePrice",
                "sale_date": "DateSold"},
    },
    # Found 2026-09-14 while auditing why Horry (4,213 board rows) sat at 0%
    # mailing: SCDOT (the intended statewide SC fallback) is confirmed dead
    # (token-walled since 2026-08-12), but Horry runs its OWN free public
    # ArcGIS MapServer, independent of SCDOT. Board parcel_id (from qpaybill)
    # is the 11-digit legacy PIN, NOT this layer's 10-digit TMS -- verified
    # live it matches the PINtext field (a string mirror of the numeric PIN
    # field). No situs/property-address field exists on this layer at all
    # (only the OWNER's mailing address columns) -- "address" left unmapped
    # on purpose; every board row already carries its own street_address from
    # its scraper source, and this cache's only job here is mailing.
    "Horry": {
        "state": "SC",
        "url": "https://www.horrycountysc.gov/parcelapp/rest/services/HorryCountyGISApp/MapServer/24/query",
        "id_fields": ["PINtext", "PIN", "TMS"],
        "map": {"owner": "OwnerName",
                "owner_mailing": ["OwnerStreet", "OwnerCity", "OwnerState", "OwnerZip"],
                # AssessedProp is the ~4% SC ratio assessment, not a value: mapping it to tax_value made the
                # tax_value*1.25 ARV fallback price Horry parcels at a fraction of worth (audit 2026-09-21)
                "market_value": "MarketProp",
                "acreage": "Acreage", "land_use": "LandUseCode",
                "sale_date": "SaleDate",
                # 2026-10-19: see _COLS's comment above -- LandUseCode is a bare numeric
                # DOR code, so this value field is the vacant/improved signal instead.
                "improvement_value": "MarketImprv"},
        # 2026-09-21: the parcel layer above has NO situs field, so horry.sqlite (765,736
        # index rows) held zero addresses and Horry leads sat at 41% address. Layer 22
        # "Addresses" on the SAME service is one point per unit (242,675 points; PIN is a
        # float such as 29612040003.0, TMS a 10-digit text; ADDRESS is the street line
        # "3936 HWY 472", UNIT is separate). VERIFIED LIVE 2026-09-21, maxRecordCount 2000.
        # build_address_overlay keys it by both PIN and TMS and keeps one address per
        # parcel, preferring the row with no UNIT / the lowest UNIT.
        "address_overlay": {
            "url": "https://www.horrycountysc.gov/parcelapp/rest/services/HorryCountyGISApp/MapServer/42/query",  # "Addresses"; was 22 until Dec 2026
            "id_fields": ["PIN", "TMS"],
            "address": "ADDRESS",
            "unit": "UNIT",
        },
    },
    # Found 2026-09-14, same audit as Horry above: Darlington (2,689 board
    # rows, 0% mailing) runs its own free public ArcGIS FeatureServer,
    # discovered via its published "Darlington County Parcel Viewer" Web Map
    # on ArcGIS Online (the Web Map's operationalLayers list the real
    # FeatureServer URL; the Item page itself never exposes it for a Web Map
    # type, only for Feature Service items directly -- Web Map needs its own
    # /data fetch). MBP/Map_Number carry the SAME dashed TMS board parcel_ids
    # already use, verified live. Zip_Code is deliberately NOT joined into
    # owner_mailing: the live field is an odd (ZIP*10000 + ZIP4) integer
    # encoding (e.g. 293072417 = 29307-2417, 290690000 = 29069 with no +4) that
    # this module's map framework has no transform hook for -- joining it
    # verbatim would bake a malformed 9-digit string onto every mailing
    # address. Address_1 + Address_2_ (street, "City ST") is still a usable,
    # correctly-formed mailing address without it.
    "Darlington": {
        "state": "SC",
        "url": "https://services5.arcgis.com/8FJikaProY6O3ncx/arcgis/rest/services/PARCELS/FeatureServer/1/query",
        "id_fields": ["MBP", "Map_Number"],
        "map": {"owner": ["Name_1", "Name_2_1"], "address": ["E911_STNUM", "E911_STREE"],
                "owner_mailing": ["Address_1", "Address_2_"],
                "market_value": "TOT_MARKET", "tax_value": "ASSESSED_V",
                "acreage": "GIS_ACRES", "land_use": "LANDUSE"},
    },
    # Found 2026-09-14, same audit: Lexington (2,214 board rows, 0% mailing).
    # Rich CAMA layer -- discovered via the county's own ArcGIS Online GIS
    # account ("lexcogis") publishing a plain Map Service, not buried in a Web
    # Map/Experience Builder config this time. TMS matches board parcel_id
    # format exactly (dashed, e.g. "004121-01-024"), verified live on 3 real
    # board rows.
    "Lexington": {
        "state": "SC",
        "url": "https://maps.lex-co.com/agstserver/rest/services/Property/MapServer/4/query",
        "id_fields": ["TMS", "TMS_No_Dash"],
        "map": {"owner": "Owner",
                "address": ["PropAddr_Num", "PropAddr_Str", "PropAddr_Suf"],
                "owner_mailing": ["MailAddr", "MailAddr2", "MailAddr3",
                                   "MailAddr_City", "MailAddr_State", "MailAddr_Zip"],
                "market_value": "MktTotal", "tax_value": "TaxableTotal",
                "acreage": "Acres", "living_sqft": "SqftLA",
                "land_use": "PropTypeDesc", "sale_price": "SalePrice",
                "sale_date": "SaleDate"},
    },
    # Found 2026-09-14, same audit: Lancaster (911 board rows, 0% mailing).
    # Own FeatureServer, found via an ArcGIS Online item under a third-party
    # "layermanager" account (a common pattern for a county that contracts its
    # GIS hosting out) rather than the county's own name -- worth remembering
    # for future county searches when a direct county-owner search comes up
    # empty. PIN matches board parcel_id format exactly (dashed with a
    # trailing ".00", e.g. "0068J-0H-012.00"), verified live. No market/
    # assessed value field on this layer (owner+mailing+situs+sale only).
    #
    # vacant_lot gap check 2026-11-19 (round 53, Georgetown/Jasper/Lancaster/Clarendon/
    # Dillon/Union breadth attempt): land_use and improvement_value are 100% NULL in
    # lancaster.sqlite because neither key is mapped above -- confirmed this is not a
    # missed mapping. Live field list (.../FeatureServer/0?f=json) has exactly ONE
    # unmapped field, CLASS (string, length 9), confirmed 100% non-null (56,535/56,535)
    # but a MESS: distinct sample values are " " (blank/whitespace), "0", "01", "1",
    # "129", "140", "2020", "216"... -- inconsistent digit-length codes with no
    # CodedValueDomain on the service (domain: null) and no published legend found.
    # No market/assessed/building-value field of ANY kind exists on this layer (same
    # confirmed-absent as the docstring above already says) -- so even mapping CLASS as
    # land_use would pass enrichment_vacant_landuse.py's bare-digit gate for most rows
    # but then dead-end at `imprv = rec.get("improvement_value")` being permanently None
    # (no field to source it from), which the gate correctly refuses to guess past. This
    # is the same structural dead end as Georgetown/Jasper below, not a quick fix.
    # SEPARATE OPEN ITEM, not chased further this round: live returnCountOnly on this
    # layer today reports 56,535 parcels vs 79,291 rows in the current cache (refreshed
    # 2026-11-15) -- a ~29% drop. Could be a live-service blip or a real roll change;
    # worth a second live count before the next scheduled refresh overwrites the cache.
    "Lancaster": {
        "state": "SC",
        "url": "https://services3.arcgis.com/rJcpRneDUBgTeCT3/arcgis/rest/services/LC_Parcels/FeatureServer/0/query",
        "id_fields": ["PIN", "PIN2"],
        "map": {"owner": "OWNER_NAME", "address": "PROP_LOCAT",
                "owner_mailing": ["OWNER_ADDR", "OWNER_CITY", "OWNER_STAT", "OWNER_ZIP"],
                "acreage": "ACRES", "sale_price": "SALE_PRICE"},
    },
    # Found 2026-09-14, same audit: Barnwell (886 board rows, 0% mailing).
    # Found by guessing an AGOL account-name pattern ("barnwellcountysc")
    # after generic keyword search returned nothing -- worth trying this
    # pattern class (<county>countysc, <county>gis, gis<county>, etc.) before
    # concluding a county has no independent layer. Very rich CAMA export
    # (110 fields: mailing, situs, sqft, beds/baths, year built,
    # owner-occupied flag, sale history). TaxPIN matches board parcel_id for
    # UN-suffixed parcels; board parcel_ids with a trailing ".NN" sub-parcel
    # suffix (about 2 of 5 sampled) have no exact match on this layer at
    # all -- it only carries the PARENT parcel. Left as a straight miss
    # rather than falling back to the parent's data, which could be a
    # different owner for a split sub-parcel.
    "Barnwell": {
        "state": "SC",
        "url": "https://services8.arcgis.com/qqnlHdXochyJPfSY/arcgis/rest/services/ParcelData_ExportFeatures/FeatureServer/2/query",
        "id_fields": ["TaxPIN", "Map_Number"],
        "map": {"owner": ["Name", "Name_2"],
                "address": ["Street_Number_E911", "Street_Name_E911"],
                "owner_mailing": ["Address_1", "Address_2"],
                # Tot_Assesd_Value is SC's 4%/6% ASSESSED figure, not a value. The county's
                # market figure is published in three parts (2026-12-30).
                "market_value": {"sum": ["Tot_Market_Acres", "Tot_Market_Lots", "Tot_Market_Bldgs"]},
                "tax_value": {"sum": ["Tot_Market_Acres", "Tot_Market_Lots", "Tot_Market_Bldgs"]},
                "acreage": "Tot_Number_Acres", "living_sqft": "SqFt_Total",
                # land_use (PT163_Class) is SC's 4%/6% owner-occupancy RATIO
                # class (1/2/3/4/6), not a vacant/improved flag -- confirmed
                # live, it does not itself correlate with vacancy (noisy
                # 18-82% zero-building-value rate per class). It still serves
                # as the bare-digit "numeric DOR code" gate
                # enrichment_vacant_landuse.py's improvement_value fallback
                # requires; the actual vacant/improved decision is entirely
                # improvement_value, added 2026-10-19 (vacant_lot sweep).
                # Tot_Market_Bldgs (this layer's own building-VALUE field,
                # distinct from Tot_Number_Bldgs, a building-COUNT field used
                # here only as ground truth) agrees with
                # Tot_Number_Bldgs==0 on 1973/2000 (98.65%) live-sampled rows
                # -- same caliber as Horry's proven MarketImprv split.
                # Unlike Greenwood's BuildingValue (NULL for vacant parcels,
                # which the fallback's `imprv is None` guard correctly
                # refuses to treat as zero -- a real null-vs-zero gap, not
                # fixed here), Barnwell's field uses a literal 0, so no
                # enrichment-code change is needed.
                "land_use": "PT163_Class", "improvement_value": "Tot_Market_Bldgs"},
    },
    # --- 2026-09-15: SC mailing-gap sweep, found via a scouting pass over the
    # 10 remaining zero-parcel-cache counties. Both verified live directly
    # (not just via the scouting pass) before being wired in here.
    "Saluda": {  # Saluda was 0% mailing on 428 board rows
        # Own ArcGIS Server at saludacountysc.net, found via the county's
        # classic ArcGIS JS 3.x "SaludaCountyViewer" app (its js/settings.js
        # hard-codes this query URL). Layer 4 is a JOIN VIEW of two SDE
        # tables (Parcels + AssessorData), so every field name below is
        # fully qualified with its source table -- unusual, but confirmed
        # live: 15,566 parcels, count verified via returnCountOnly.
        "state": "SC",
        "url": "https://saludacountysc.net/arcgis/rest/services/ParcelViewers/PublicWebsite_Pro/MapServer/4/query",
        "id_fields": ["SDE.DBO.Parcels.TaxMapNumber", "SDE.DBO.AssessorData.Map_Number"],
        # Situs (Street_Number_E911/Street_Name_E911/PhysicalAddress) came back
        # NULL on all 5 rows sampled live -- mapped anyway since some parcels
        # may carry it, but expect near-zero situs coverage from this layer.
        # Zip_Code is the same malformed ZIP*10000+ZIP4 integer encoding
        # already documented for Darlington (e.g. 290723914 = 29072-3914);
        # left OUT of owner_mailing on purpose -- Address_1 + Address_2
        # ("City ST") is still a usable mailing address without it.
        #
        # vacant_lot re-check 2026-11-16 (gap_matrix "sourced-not-built" sweep, closing
        # the question the 2026-10-29 session left open for this county): the Parcels
        # table (not AssessorData) carries a genuine "LandUse" text field -- not a bare
        # numeric DOR code, which is what made this worth checking live. But it is
        # essentially empty: only 181/15,601 parcels (1.2%) carry any value at all, and a
        # 15-row live sample of the populated ones was 15/15 "Church" -- this is a sparse
        # institutional/exempt-use tag, not a general vacant-vs-improved classifier. Not
        # usable; do not map "land_use" to it.
        "map": {"owner": ["SDE.DBO.AssessorData.Name", "SDE.DBO.AssessorData.Name_2"],
                "address": ["SDE.DBO.AssessorData.Street_Number_E911", "SDE.DBO.AssessorData.Street_Name_E911"],
                "owner_mailing": ["SDE.DBO.AssessorData.Address_1", "SDE.DBO.AssessorData.Address_2"],
                "acreage": "SDE.DBO.AssessorData.Tot_Number_Acres",
                # the county's market figure, in three parts (Tot_Assesd_Value is 4%/6% of it)
                "market_value": {"sum": ["SDE.DBO.AssessorData.Tot_Market_Acres",
                                         "SDE.DBO.AssessorData.Tot_Market_Lots",
                                         "SDE.DBO.AssessorData.Tot_Market_Bldgs"]},
                "tax_value": {"sum": ["SDE.DBO.AssessorData.Tot_Market_Acres",
                                      "SDE.DBO.AssessorData.Tot_Market_Lots",
                                      "SDE.DBO.AssessorData.Tot_Market_Bldgs"]}},
    },
    "Calhoun": {  # Calhoun was 0% mailing on 512 board rows
        # AECOM-hosted ArcGIS Server, found via the county's Esri Web
        # AppBuilder app (gis.aecomonline.net/Calhounparcel) whose
        # config.json points at a webmap item on the county's own ArcGIS
        # Online org (calhouncountysc.maps.arcgis.com) -- the webmap's
        # operationalLayers exposed this real MapServer URL. Confirmed live:
        # 13,867 parcels, TMS format matches board parcel_id exactly
        # (dashed, e.g. "168-00-02-027").
        #
        # Tot_Market_Appr and Sale_Price are comma-formatted strings
        # ("15,700"), which is what prompted the comma-strip fix in
        # _map_val above -- without it this layer's value fields silently
        # dropped to None on every row. Owner is NULL/empty on every row
        # sampled live; the real name lives in Name1/Name2.
        #
        # sale_date deliberately NOT mapped: Sale_Date here is a STRING
        # YYYYMMDD ("20180129", or "00000000" for no sale), not the epoch-
        # millisecond esriFieldTypeDate _iso_date() is built to parse. Fed
        # through as-is it either gets caught by the null-date guard
        # (0 -> None, correct by luck) or silently discarded as
        # implausible (any real 8-digit YYYYMMDD is far too small to be a
        # real epoch-ms timestamp) -- wrong either way. Fixing _iso_date to
        # detect this second date shape is out of scope for one county's
        # sale_date field when owner_mailing is what this cache exists for;
        # left unmapped rather than silently wrong.
        #
        # vacant_lot re-check 2026-11-16 (gap_matrix "sourced-not-built" sweep): this
        # AECOM-hosted host is DOWN -- both the layer's own ?f=json and the bare
        # /arcgis/rest/services root timed out (curl exit 28, 15-20s, 3 consecutive
        # attempts) rather than answering or even 403ing. Could not live-check whether
        # a land_use/class field exists here at all. Not the same problem the
        # 2026-10-29 session scoped (it never got far enough to check); re-try once
        # the host answers again.
        # RE-CONFIRMED STILL DOWN 2026-11-29 (13 days later, same signature -- HTTP 000,
        # full connection timeout, not a 403/block). This is a genuine, persistent
        # outage, not a transient blip. Next recheck should be at least several more
        # days out, not every session.
        #
        # RE-CONFIRMED STILL DOWN AGAIN 2026-12-02 (vacant_lot gap-matrix follow-up, this
        # session; 3 days earlier than the 11-29 note's own "not before ~12-05" guidance,
        # done anyway because this round's task required a fresh live check rather than
        # trusting the standing note). 5 separate live probes today, same exact signature
        # every time: the service root (?f=json) AND this layer's own /2?f=json (tried
        # twice, once with a 20s and once with a patient 30s timeout, plus one full -v
        # trace against the bare /arcgis/rest/services root) all hang with ZERO bytes
        # returned -- curl exit 28, never a 403/404/error-JSON. Meanwhile the AECOM web-
        # adaptor FRONT END is demonstrably alive and fast: the Esri Web AppBuilder viewer
        # HTML (gis.aecomonline.net/Calhounparcel/) returns 200 in 0.66s, the bare /arcgis/
        # path 302-redirects to the exact rest/services URL that then hangs in 0.44s, and
        # the county's own public AGOL webmap item's /data?f=json (a DIFFERENT host,
        # www.arcgis.com, not this one) returns clean JSON in 0.41s. That split -- instant
        # front end, dead-silent backend -- is the same "web adaptor up, ArcGIS Server
        # instance down/unreachable behind it" shape documented on 11-16 and 11-29, now a
        # 3rd/4th independent confirmation spanning 16+ days. This is also what today's
        # separate lt_elderly_disabled sibling-signal check for this same county found
        # (same 3-attempt curl-28 signature, up to 50s); note for anyone skimming that
        # research note in isolation -- its one-line summary ("no usable exemption field")
        # is easy to misread as "reached the schema and it lacked the field." It did NOT
        # reach any schema at all, same as here. Net: could not check for a `land_use` or
        # `improvement_value` field (the two shapes enrichment_vacant_landuse.py's gate
        # recognizes) because the data endpoint itself never answers -- so NO field is
        # mapped below this round. gap_matrix's "sourced-not-built" / "add the county
        # parcel layer ... to parcel_cache" next_action is itself stale on top of the
        # outage: this layer has been registered in PARCEL_LAYERS since 2026-09-15 (for
        # owner_mailing, below) -- "add the layer" was never the real blocker here, a live
        # backend to query is. Do not re-check again before a few more days out from
        # 2026-12-02 (i.e. not before ~2026-12-06/07) absent a new lead.
        #
        # FIXED 2026-12-02 (lt_elderly_disabled round 14, later the same day as the
        # "RE-CONFIRMED STILL DOWN AGAIN" note above -- this is the new lead that note
        # said to wait for). The AECOM host is still genuinely dead -- nothing above is
        # wrong -- but it turns out to be a STALE endpoint, not the county's only one.
        # Calhoun's own official Assessor page (calhouncounty.sc.gov/node/44) links a
        # county-run Esri Experience Builder app (AGOL item
        # 8c841cabb5e64878b55cabf687a95688, owner shamilton@calhouncounty.sc.gov --
        # confirmed the real SC county. NOT gis.calhouncounty.org, a same-session dead
        # end: that domain's own MapServer lists Anniston/Jacksonville/Fort McClellan/
        # Pelham Range layers -- Calhoun County, ALABAMA, a pure name collision, not
        # this county). The Experience app's own data config points at a real, live,
        # fast replacement: services5.arcgis.com/B3Zo1xqTw8CidOoF/arcgis/rest/services/
        # WebParcels/FeatureServer/0 -- 13,905 parcels (returnCountOnly, live 2026-12-02),
        # same TMS join key, and the IDENTICAL field names this entry's map already uses
        # (TMS, Name1/Name2, Mailing_Address, Mailing_City_State_ZIP, Property_Address,
        # Acres, Tot_Market_Appr, Sale_Price all present verbatim) -- so only the url
        # below changed; the map dict needed no edits.
        #
        # Full 27-field schema pulled live from the new layer (the check this fix was
        # made for): OBJECTID, TMS, Name1, Name2, Owner, Mailing_Address,
        # Mailing_City_State, Mailing_ZIP_Code, Mailing_City_State_ZIP, Sale_Price,
        # Sale_Date, Deed_Book, Deed_Page, Plat_Book, Plat_Page, Property_Street_Number,
        # Property_Street_Name, Property_Address, Subdiv, District, Fire_Code, Lots,
        # Acres, Tot_Market_Appr, Test_Date, Shape__Area, Shape__Length. No Exempt/
        # Homestead/Senior/Disabled/Blind-shaped field anywhere -- genuinely no personal
        # tax-exemption signal on this county's real, current, live parcel layer
        # (declined_registry.json, SC/Calhoun/lt_elderly_disabled). This also answers
        # the vacant_lot question the "RE-CONFIRMED STILL DOWN" notes above left open:
        # no land_use/class field and no improvement-value-shaped field exists either
        # (Tot_Market_Appr is the only money field, a combined total, same as before) --
        # vacant_lot stays correctly unmapped here, now because the schema says so, not
        # because the host is unreachable.
        "state": "SC",
        "url": "https://services5.arcgis.com/B3Zo1xqTw8CidOoF/arcgis/rest/services/WebParcels/FeatureServer/0/query",
        "id_fields": ["TMS"],
        "map": {"owner": ["Name1", "Name2"], "address": "Property_Address",
                "owner_mailing": ["Mailing_Address", "Mailing_City_State_ZIP"],
                "market_value": "Tot_Market_Appr", "acreage": "Acres",
                "sale_price": "Sale_Price"},
    },
    "Laurens": {  # TMS (dash format); layer has situs but no value field
        "url": "https://laurenscountygis.org/arcgis/rest/services/Pebble/TaxParcel/MapServer/5/query",
        "id_fields": ["TMS"],
        "map": {"owner": "Owner", "address": "Property_Address", "acreage": "Acres",
                "owner_mailing": ["Mailing_Address", "Mailing_City_State_ZIP"],
                "sale_price": "Sale_Price"},
    },
    # --- 2026-08-30 backbone additions (field maps probed live, valid certs) ---
    "Pickens": {  # SC dashed PIN e.g. "4037-00-34-5506"; open FeatureServer layer 6 (66k parcels)
        "url": "https://services1.arcgis.com/59960rq18IxUcAVI/arcgis/rest/services/Pickens_Open_data/FeatureServer/6/query",
        "id_fields": ["PIN", "ACCTNO"],   # ACCTNO = tax account (e.g. "R0084565")
        "map": {"owner": "NAME1", "address": "LOCADD", "acreage": "ACRES"},  # no total-value field on this layer
    },
    "Gaston": {  # PIN = dashed 10-digit; PID = numeric account; 117k parcels
        "url": "https://gis.gastoncountync.gov/publicgis/rest/services/PublicGIS/Parcels/MapServer/11/query",
        "id_fields": ["PIN", "PID"],
        # FMV_TOTAL (not TOTVAL — reads 0 on exempt parcels); CALCAC (not DEEDAC)
        "map": {"owner": "JAN1_NAME1", "address": "WHOLE_ADDRESS", "market_value": "FMV_TOTAL", "acreage": "CALCAC"},
    },
    "Polk": {  # TMS map-page format e.g. "P92-42"; 17k parcels
        "url": "https://services1.arcgis.com/23uf7jKvz6SRPFWJ/arcgis/rest/services/Parcel_view/FeatureServer/0/query",
        "id_fields": ["TMS"],
        "map": {"owner": "OWNAM1", "address": "PHYSICAL_STREET_ADDRESS",
                "market_value": "TOTAL_TAX_VALUE", "acreage": "DEEDED_ACRES"},
    },
    "Oconee": {
        # ADDED 2026-09-13, overturning the note that used to sit here. It said Oconee's
        # ArcGIS server "rejects bulk paginated export (returns 0 rows to resultOffset
        # queries)" and that "the layer carries no situs street field anyway".
        #
        # Both halves were tested against the wrong service. The CitizenServe layer 5
        # (GISDATA.DBO.assessordata_Registered) answers resultOffset 0, 5,000 AND 60,000
        # with rows, so pagination works. It has no situs -- that half stands -- but it
        # carries the OWNER MAILING ADDRESS on 68,091 of 68,091 parcels, which is the
        # field Oconee actually needed: the county sat at 33% mailing on 2,682 board rows.
        #
        # The join key looked wrong at first glance: some `pin` values are short
        # ("00022"). But the layer also holds proper TMS pins with trailing whitespace
        # ("002-00-01-001   "), and three real board parcels were looked up by hand and
        # all three hit -- 226-00-04-016, 161-00-04-015, 306-02-01-003.
        "url": "https://arcserver2.oconeesc.com/arcgis/rest/services/CitizenServe/MapServer/5/query",
        "id_fields": ["pin"],
        "map": {"owner": "current_owner",
                "owner_mailing": ["owner_street", "owner_citystate", "owner_zip"],
                "acreage": "proval_acres", "land_use": "legal_descr",
                "address": None, "market_value": None},
    },
    "Transylvania": {  # dash-PIN; ADDRESS_1/3 are owner mailing, so owner+value+acre only
        "url": "https://gis.transylvaniacounty.org/server/rest/services/Parcels/MapServer/2/query",
        "id_fields": ["PIN"],
        "map": {"owner": "OWNER_NAME", "market_value": "ASSESSED_V", "acreage": "ACRES",
                "living_sqft": "HEATED_SQ_",
                "sale_price": "SALE_PRICE"},
    },
    # --- 2026-08-18: 4 more counties added (verified live, bulk-exportable) ---
    "Gaston": {  # 117,571 parcels; PIN (dash format) or AKPAR (internal int)
        "url": "https://gis.gastoncountync.gov/publicgis/rest/services/PublicGIS/Parcels/FeatureServer/11/query",
        "id_fields": ["PIN", "AKPAR", "PID"],
        "map": {"owner": "CURR_NAME1", "address": "PHYSSTRADD",
                "market_value": "FMV_TOTAL", "tax_value": "TOTVAL", "acreage": "CALCAC",
                "living_sqft": "SQFT", "land_use": "property_use",
                "owner_mailing": "CURR_ADDR1"},
    },
    "Mitchell": {  # 17,664 parcels; GISPIN (dash format) is the board id
        "url": "https://mapping.mitchellcountync.gov/arcgis/rest/services/WebMapNew/MapServer/12/query",
        "id_fields": ["GISPIN", "PIN", "TaxAcct"],
        "map": {"owner": "Owner1", "address": "LocAddr",
                "market_value": "Total", "acreage": "LegalAc",  # tax_value was Land (land only; audit 2026-10-09)
                # living_sqft was "Dwelling": the DWELLING VALUE in dollars (live 2026-10-09: 420,900
                # on a 492,600 total), not an area (audit column_accuracy); no area field mapped
                "owner_mailing": ["MailAddr", "MailCity", "MailState", "MailZip"]},
    },
    "Polk": {  # 16,878 parcels; TMS (dash format) is the board id
        "url": "https://services1.arcgis.com/23uf7jKvz6SRPFWJ/arcgis/rest/services/TaxParcels/FeatureServer/0/query",
        "id_fields": ["TMS"],
        "map": {"owner": "OWNAM1", "address": "PHYSICAL_STREET_ADDRESS",
                "market_value": "TOTAL_TAX_VALUE", "acreage": "DEEDED_ACRES",
                # living_sqft was "BUILDING_VALUE", a dollar amount (audit 2026-10-09
                # column_accuracy); the layer has no heated-area field
                "land_use": "NEIGHBORHOOD_CODE",
                "owner_mailing": ["OWCITY", "OWZIPA"]},
    },
    "Pickens": {  # 66,417 parcels; PIN is the board id
        "url": "https://services1.arcgis.com/59960rq18IxUcAVI/arcgis/rest/services/Pickens_Open_data/FeatureServer/6/query",
        "id_fields": ["PIN", "ACCTNO"],
        # market_value was mapped to "CalcAcres" -- an ACREAGE field in a value column.
        # The layer publishes no appraised value, so the honest mapping is None.
        # land_use was mapped to "TAXAREA" -- a tax-district code (e.g. "A16"), not a land
        # use at all; the layer's own IMPVAC field carries the real signal as plain text
        # ("Improved" / "Vacant", live-verified 2026-10-16), which the vacant-lot detector's
        # text regex already matches directly -- gap-sweep wave 4.
        "map": {"owner": "NAME1", "address": "LOCADD",
                "market_value": None, "acreage": "ACRES",
                "land_use": "IMPVAC",
                "owner_mailing": ["ADD1", "CITY", "STATE", "ZIP"],
                "sale_price": "SALEP"},
    },
    # --- 2026-08-19: Anderson SC (city-of-Anderson ArcGIS, 114,516 parcels) ---
    "Anderson": {  # TMS is the board id; layer has owner+mailing+situs+value+sale
        "url": "https://gis.cityofandersonsc.com/arcgis/rest/services/WaterUtilities/County_Parcels/FeatureServer/0/query",
        "id_fields": ["TMS"],
        "map": {"owner": "OWNER", "address": "PHYS_ADDR",
                "market_value": "MRKT_VALUE", "acreage": None,
                "living_sqft": None, "land_use": None,
                "sale_price": "SALE_PRICE"},
    },
    # =====================================================================
    # 2026-09-21 COUNTY-BREADTH ENTRIES  (docs/county_breadth_research_2026-09-21.md)
    #
    # These eight SC counties had NO parcel cache, which is why their leads carry 0%
    # mailing, value and address. Each entry was fetched LIVE the same day: the count is
    # the server's returnCountOnly, the field map was checked against one real row, and
    # field population was measured on a 200-row sample spread across the layer. The
    # weekly refresh (scripts/refresh_parcel_cache.py) still re-verifies completeness
    # (downloaded == returnCountOnly) before a cache file is ever replaced.
    #
    # NOT ADDED, and why (all in the research doc): Richland (custom Leaflet/PHP viewer,
    # no ArcGIS REST -- its OWN host still has none, confirmed again live 2026-11-06; see
    # the Richland entry below for the DIFFERENT, third-party host that does carry a real
    # layer), Kershaw (open Parcels_view is geometry + acres only -- still true of the
    # county's OWN ArcGIS Hub portal, confirmed live 2026-11-06; see the Kershaw entry below
    # for the same third-party host), Marion / Williamsburg / Clarendon / Marlboro (WTH
    # "tgis" viewer, no REST), Edgefield / Fairfield (qPublic behind a Cloudflare challenge),
    # Dorchester (open, but see the research doc: verified and held back).
    #
    # 2026-11-06: Cherokee SC re-checked live for the same gap_matrix sweep -- still a genuine
    # dead end. The county's own GIS page (cherokeecountysc.gov/gis-mapping/gis-parcel-map/)
    # links out to exactly one parcel source, qpublic.schneidercorp.com/Application.aspx?
    # App=CherokeeCountySC&Layer=Parcels&PageType=Search, which returns Cloudflare's "Just a
    # moment..." JS-challenge page (HTTP 403) to a plain request -- the same wall already
    # documented for Edgefield/Fairfield above. No separate ArcGIS-hosted layer exists for this
    # county on ArcGIS Online (portal search by name, by bbox, and by the county's likely org
    # account all came back empty); nc_heir_estate_parcels.py's own docstring already says the
    # same thing ("SC:Cherokee has no ArcGIS parcel layer at all (qPublic-only)"). Not added.
    # =====================================================================
    "Florence": {
        # 70,098 parcels. TMS is the dashed 5-2-3 form ("00001-04-001") and TMSNODASH the
        # same digits; both are indexed. OWNERNAME is the owner. ADD2 is the mailing
        # street line and ADD3 the city/state/zip line ("LYNCHBURG            SC29080",
        # state glued to the ZIP -- _tidy_mailing splits it). ADD1 (27% populated) is a
        # second name or "C/O ..." line, NOT address, and is left out on purpose: the
        # first live dry-run stored "CRANFORD RANDY A 4001 BYRNES BLVD FLORENCE SC 29506"
        # with it in. ADDR_SITE is the situs, populated on ~74% of
        # parcels. TOTBDGVAL is the BUILDING value only (land is not published on this
        # layer), so it is deliberately NOT mapped to market_value or tax_value: a
        # building-only figure would understate every improved parcel's ARV.
        "state": "SC",
        "url": "https://services1.arcgis.com/40L6yX6OtdCifNez/arcgis/rest/services/County_Tax_Parcel/FeatureServer/0/query",
        "id_fields": ["TMS", "TMSNODASH"],
        "map": {"owner": "OWNERNAME", "address": "ADDR_SITE",
                "owner_mailing": ["ADD2", "ADD3"],
                "acreage": "CALCULATED_ACREAGE"},
    },
    "Charleston": {
        # 197,677 parcels on the county's ENERGOV self-service map service (open, no
        # token; maxRecordCount 1000, resultOffset paging verified). PID is the 10-digit
        # parcel id ("5830600047"). OWNER1/OWNER2 are the owners, MAIL_* the split mailing
        # block, APPRAISAL = LAND_APPR + IMP_APPR = total appraised market value (checked:
        # 285,200 + 819,900 = 1,105,100). The parcel layer has NO situs; the county's
        # address points (70,072 of them, same service, keyed by PID, one per unit with
        # a UNIT column) fill it for the ~35% of parcels that have a structure address.
        "state": "SC",
        "url": "https://gisccapps.charlestoncounty.org/arcgis/rest/services/ENERGOV/energov_css/MapServer/4/query",
        "id_fields": ["PID"],
        "map": {"owner": ["OWNER1", "OWNER2"],
                "owner_mailing": ["MAIL_ST_NO", "MAIL_ST_NAME", "MAIL_ST_TYPE",
                                  "MAIL_2ND_ADDR", "MAIL_2ND_ADDT", "MAIL_CITY",
                                  "MAIL_STATE", "MAIL_ZIP"],
                "market_value": "APPRAISAL", "acreage": "ACREAGE",
                "land_use": "CLASS_CODE", "sale_price": "SALE_PRICE",
                "sale_date": "DOC_DATE"},
        "address_overlay": {
            "url": "https://gisccapps.charlestoncounty.org/arcgis/rest/services/ENERGOV/energov_css/MapServer/0/query",
            "id_fields": ["PID"],
            "address": "WHOLE_ADDRESS",
            "unit": "UNIT",
        },
    },
    "Berkeley": {
        # 123,050 parcels on the county's public "internet" map service, layer 4 (layers
        # 4 and 5 are the same polygons drawn yellow and black). O_TMS is the 10-digit
        # TMS. OwnerName plus StreetAddress1/2, City, StateProvince, Zip are the MAILING
        # block; GIS_Address is the situs (82% over an 800-row sample spread across the
        # layer, but only 49% in one window, so it varies by area). TotalTaxValue tracks recent
        # sale prices at about 1.0x (8 Limetree Ln / Scarlet Oak Ct rows checked:
        # 323,035 vs a 220,000 sale in 2016, 427,110 vs 425,000 in 2021) so it is a market
        # figure, not a 4% assessed one. Berkeley's PayStar rows already carry mail; this
        # adds the VALUE (0% today) and the situs.
        #
        # 2026-10-20 vacant_lot gap check: this layer is a DEAD END for that column. Its full
        # 26-field schema (live-checked against the service's own ?f=json metadata) has no
        # land_use/property-class field and no building/improvement value of any kind -- only
        # the single combined TotalTaxValue above, so neither enrichment_vacant_landuse.py's
        # text-landuse nor its _VALUE_ONLY_NO_LANDUSE (Sumter-style) fallback can read anything
        # here. The real fix lives on a DIFFERENT already-built Berkeley source instead:
        # counties_sc.berkeley_paystar_tax's own per-invoice assetMetaJson carries
        # TotalBuildingCount (the county's CAMA structure count) -- see
        # enrichment_berkeley_vacant_lot.py.
        "state": "SC",
        "url": "https://gis.berkeleycountysc.gov/arcgis/rest/services/internet/MapServer/4/query",
        "id_fields": ["O_TMS"],
        "map": {"owner": "OwnerName", "address": "GIS_Address",
                "owner_mailing": ["StreetAddress1", "StreetAddress2", "City",
                                  "StateProvince", "Zip"],
                "market_value": "TotalTaxValue", "acreage": "TotalAcres",
                "sale_price": "SalePrice", "sale_date": "SaleDate"},
    },
    "Aiken": {
        # 103,207 parcels for the WHOLE COUNTY (TaxDistrict values run from
        # "UNINCORPORATED" to "NORTH AUGUSTA CITY"), served by the City of Aiken's
        # ArcGIS Server PublicGIS service, layer 13. The county itself sells its GIS data
        # and hides the assessor map behind qPublic, so this city-hosted layer is the
        # only open bulk source; if it disappears the county has none. PARCEL_ASR is the
        # dashed county TMS ("108-14-04-009"), PARC_NO an older spaced form. AssessedValue
        # is a 4-6% ratio figure and is deliberately NOT mapped.
        #
        # 2026-10-20: `improvement_value` = ImprovementValue. A pasted-document claim said
        # PropertyClassType spells vacancy out as text ("VACANT"-ish); checked live against
        # the WHOLE layer (`PropertyClassType LIKE '%VACANT%'` etc., all 4 spellings) and it
        # is FALSE -- 0 of 103,317 rows. PropertyClassType is SC's 4-6% owner-occupancy ratio
        # class spelled out as text (OWNER OCCUPIED RESIDENTIAL / NON-OWNER OCCUPIED
        # RESIDENTIAL / AGRICULTURAL / COMMERCIAL / EXEMPT / GOVERNMENT / NON-QUALIFIED LAND
        # / ...) -- the same field Barnwell's digit-coded PT163_Class already documents, just
        # spelled out instead of numbered, and just as noisy per class alone (live-checked
        # zero-ImprovementValue rate: 6.1% of OWNER OCCUPIED RESIDENTIAL, 51% of NON-OWNER
        # OCCUPIED RESIDENTIAL, 60.6% of AGRICULTURAL, 98.0% of NON-QUALIFIED LAND -- the
        # same per-class spread already on record for Barnwell, not a vacant/improved flag by
        # itself). ImprovementValue IS the real improvement-dollar-value field (ImprovementValue
        # IS NULL on only 210/103,317 rows -- not Greenwood's NULL-means-vacant shape, a literal
        # 0 is used here), wired into enrichment_vacant_landuse.py's existing numeric-fallback
        # mechanism via a county allowlist (PropertyClassType is text, not a bare digit, so it
        # needs the allowlist to reach that fallback at all). The county's own assessor site
        # (qpublic.net/sc/aiken) could not be used to ground-truth individual parcels: it sits
        # behind a click-through terms-of-service gate, a wall this project does not cross.
        "state": "SC",
        "url": "https://gis.cityofaikensc.gov/arcgis/rest/services/PublicGIS/MapServer/13/query",
        "id_fields": ["PARCEL_ASR", "PARC_NO"],
        "map": {"owner": "OwnerName", "address": "LocationAddress",
                "owner_mailing": ["OwnerMailingAddress", "OwnerMailingCity",
                                  "OwnerMailingState", "OwnerMailingZip"],
                "market_value": "TotalMarketValue", "acreage": "Acres",
                "land_use": "PropertyClassType", "sale_price": "SalePrice",
                "sale_date": "SaleDate", "improvement_value": "ImprovementValue"},
    },
    "Greenwood": {
        # 39,553 parcels on the county's own ArcGIS Server, CAMA layer 9: a full CAMA
        # record with situs, owner, mailing, market and tax value and building sqft.
        # PIN is dashed ("6913-674-230"). MailAddress is the street line and
        # MailCityState "GREENWOOD, SC 29648-0000". TaxValue_Total (65,600 vs
        # MarketValue_Total 74,000 on the sample) is the capped appraisal, not the 4-6%
        # assessed figure, so it is safe as tax_value. DeedAcres is only ~4% populated.
        #
        # 2026-10-20: `improvement_value` = BuildingValue. PropType (Residential/Mobile
        # Home/Commercial/Other/Farm-Timber/Multi-Family, live-sampled) is a coarse land-use
        # CATEGORY with no "Vacant" bucket at all, so the text matcher can never flag a vacant
        # Residential-class lot here. BuildingValue IS NULL on 17,114/39,555 (43.3%) parcels
        # and the literal value 0 never appears (`BuildingValue = 0` returns 0 rows) --
        # confirming the pasted-document claim that this layer encodes "no structure" as a
        # database NULL, not a numeric 0. Live correlation check (1,800-row NULL-only
        # sample, ground truth = SqFt>0 or YearBuilt set) varies sharply BY PropType --
        # Farm/Timber 89.9%, Residential 86.0%, Other 75.3% and Mobile Home 56.7% precision
        # are all well above the 38.1% base rate, but Commercial 19.4% and Multi-Family
        # 10.5% are BELOW it (worse than a coin flip -- a large commercial/multi-unit
        # structure's value is evidently tracked somewhere this one field doesn't capture).
        # Those two PropTypes are excluded; the rest are wired in at the existing weight-10
        # (weak, non-attribute) vacant_lot signal level -- see enrichment_vacant_landuse.py's
        # NULL-means-zero county allowlist, which exists only for this county: Aiken's
        # equivalent field uses a literal 0, not NULL, and must not get this treatment.
        #
        # OWNER-DECISION, UNRESOLVED (2026-10-20): mapping `improvement_value` currently
        # blocks this county's cache from EVER completing a refresh. Two live refresh
        # attempts both stopped at exactly 3,750/39,555 (15 pages of the configured
        # page=250) -- not random bad luck, the SAME offset both times. Binary-searched it
        # live: isolated single-row requests (resultRecordCount=1) at offsets 3750-3809
        # show the county's OWN backend returns a real HTTP 502 specifically when
        # BuildingValue (or the related TotalImprovementsValue) is in outFields for at
        # least one row in that window -- the identical request minus that one field
        # succeeds immediately. Every request against this layer already takes ~30s
        # regardless of outcome (a slow CAMA join, not new), so this is not the
        # already-documented "above 250 rows/page" timeout; it is a second, independent
        # backend defect, and because _download_rows fetches every mapped field in ONE
        # combined query, it blocks owner/address/mailing/value too, not just this field.
        # Decoupling it into its own address_overlay-style query would not help -- that
        # path is held to the identical completeness gate and would hit the same poisoned
        # row(s) on its own pass. No cache file exists for this county yet (confirmed: it
        # never has, despite being configured since 2026-09-21), so this does not regress
        # a previously-working cache -- but it does mean the mapping below, while verified
        # correct in isolation, cannot currently be bulk-refreshed end-to-end. Left mapped
        # anyway (correct, tested via mocks) rather than reverted silently; a real fix
        # needs either the county's backend to recover or a per-page fallback that retries
        # a failing page with this one field dropped, neither attempted here.
        # rollback_exposure DECLINED (round 65, 2026-11-19; see docs/gap_matrix/
        # declined_registry.json). This layer's only land-vs-tax gap is MarketValue_Total vs
        # TaxValue_Total/CapValue_Total -- SC's universal reassessment CAP (same thing this
        # comment block already calls "the capped appraisal, not the 4-6% assessed figure"),
        # not an ag-use/present-use deferral: a live PropType='Farm-Timber' AND MarketValue_
        # Total>TaxValue_Total query returns ZERO rows countywide, while the identical query
        # against PropType='Residential' hits on nearly every sampled row. No AgUseValue/
        # SpecialAssessment field exists anywhere in this layer's 72 fields. Do not re-wire
        # rollback_exposure off TaxValue_Total/CapValue_Total for this county.
        "state": "SC",
        "page": 250,   # the CAMA join answers 502 (backend timeout) above about 250 rows a page with this field set
        # resultOffset paging 502s past ~3,750 rows (verified 2026-12-28); paging by OBJECTID does not.
        "keyset": "OBJECTID",
        "url": "https://www.greenwoodsc.gov/arcgis/rest/services/Operational_Layers/CAMA/MapServer/9/query",
        "id_fields": ["PIN"],
        "map": {"owner": "Owner", "address": "SiteAddress",
                "owner_mailing": ["MailAddress", "MailCityState"],
                "market_value": "MarketValue_Total", "tax_value": "TaxValue_Total",
                "acreage": "DeedAcres", "living_sqft": "SqFt", "land_use": "PropType",
                "sale_date": "PurchaseDate", "improvement_value": "BuildingValue"},
    },
    "Hampton": {
        # 14,871 parcels, published by the county's own ArcGIS Online account
        # (hamptoncountyscgis), layer 1. Same CAMA export shape as Saluda, Barnwell and
        # Calhoun. Tot_Market_Appr / Tot_Number_Acres are comma-formatted strings
        # ("4,229,310") that _map_val parses. Address1/Address2/ZIP_Code are the OWNER
        # MAILING block (ZIP_Code is a clean 5-digit string here, unlike Saluda's
        # ZIP*10000+ZIP4 integer). Street_Number_E911 is only ~52% populated, so situs is
        # often just a street name. Instrmnt_Dt is a bare YYYYMMDD string and is not
        # mapped (see Calhoun). Board parcel_ids: Hampton has ZERO rows today, so the
        # board's format is unknown; the layer's TMS carries a trailing dot
        # ("009-00-00-001.") which normalisation strips to the 10-digit form.
        #
        # vacant_lot re-check 2026-11-16 (gap_matrix "sourced-not-built" sweep, closing
        # the question the 2026-10-29 session left open for this county): live-pulled
        # the full 36-field schema (?f=json). No land_use/class/property-type field, no
        # building COUNT field, and no building-only $ value distinct from
        # Tot_Market_Appr exists anywhere on this layer -- genuinely nothing to anchor a
        # fallback on (unlike Chester's Appraised1/Buildings, see that entry). Real dead
        # end for this county's field inventory, not an unmapped-but-usable field.
        "state": "SC",
        "url": "https://services8.arcgis.com/6eabNhFouHU5vuYk/arcgis/rest/services/Parcels_Published_view/FeatureServer/1/query",
        "id_fields": ["Map_Number", "Parcel_polygons_TMS"],
        "map": {"owner": ["Name1", "Name2"],
                "address": ["Street_Number_E911", "Street_Name_E911"],
                "owner_mailing": ["Address1", "Address2", "ZIP_Code"],
                "market_value": "Tot_Market_Appr", "acreage": "Tot_Number_Acres",
                "sale_price": "Consideration"},
    },
    "Chester": {
        # 22,300 parcels (the county holds more; treat as partial until a delinquent list
        # proves otherwise) on the county's ArcGIS Online org (rjackson_ChesCnty),
        # Parcels_10_7_24. "Chester" is in DUAL_STATE_COUNTIES, so state="SC" is what
        # keeps this from ever sharing a file with an NC lookup. Name / Map_Number are the
        # dashed TMS WITH its trailing sub-parcel suffix ("047-00-00-066-000").
        # Name_1/Name_2 are owners; Mailing_Ad, Mailing__1 ("CHESTER      SC") and
        # Zip_Code are the mailing block. Land and building appraisals are separate
        # fields (Appraised_ = land, Appraised1 = building; verified on a row with
        # buildings: 84,200 + 58,400), so market_value is their {"sum": ...}. There is NO
        # situs on this layer, and the county's address points carry no parcel key.
        #
        # vacant_lot re-check 2026-11-16 (gap_matrix "sourced-not-built" sweep, closing
        # the question the 2026-10-29 session left open for this county): this layer
        # also carries Buildings (an esriFieldTypeInteger building COUNT, not currently
        # mapped) alongside Appraised1 (building $ value, already fetched but only as
        # part of market_value's sum, never exposed standalone). Both are 100% populated
        # (22,300/22,300) and agree with each other on 99.93% of parcels (9,136 vs 9,143
        # read zero; only 15 disagree) -- looks like a strong _VALUE_ONLY_NO_LANDUSE-style
        # candidate (the Richland/Kershaw/Sumter/Williamsburg shape). NOT SHIPPED: an
        # 8-parcel live satellite ground-truth spot-check (World Imagery, cropped to each
        # parcel's own polygon extent, true area centroid) on small (<1 acre) Buildings=0
        # parcels found only 1-2 clearly clean, 1 ambiguous, and 3-4 with what look like
        # real structures (sheds, a car, a mobile-home-shaped building) visible at or near
        # the parcel -- far short of the 5/5-10/10 clean bar every other fallback in this
        # file shipped on, and worse than Florence's 2/7 false-positive rate that got
        # Florence DECLINED (see declined_registry.json). Plausible cause: Chester's many
        # thin/narrow parcels sit in dense mill-village-style clusters, so a fixed-radius
        # crop can catch a neighbor's structure, or "Buildings" may not count the kind of
        # small/manufactured structures visible here. Needs a parcel-boundary-aware check
        # (not just a centroid crop) before this can be trusted -- do not map
        # improvement_value/Buildings or add "Chester" to _VALUE_ONLY_NO_LANDUSE off of
        # this pass's evidence alone.
        "state": "SC",
        "url": "https://services8.arcgis.com/7uCc8YS9s04rg0sr/arcgis/rest/services/Parcels_10_7_24/FeatureServer/0/query",
        "id_fields": ["Map_Number", "Name"],
        "map": {"owner": ["Name_1", "Name_2"],
                "owner_mailing": ["Mailing_Ad", "Mailing__1", "Zip_Code"],
                "market_value": {"sum": ["Appraised_", "Appraised1"]},
                "acreage": "DEED_ACRES"},
    },
    "Greenville": {
        # 244,178 parcels. The county MOVED this data: the GreenvilleJS/Map_Layers_JS
        # service that greenville_hard_distress.py reads (243,750 parcels, verified
        # 2026-08-03) now answers HTTP 500 "Service ... not found" and the server root
        # lists only a geocoder. Its replacement is arcgis3/.../GreenvilleNJ/QueryLayers
        # (open, no token, maxRecordCount 2000), found by the Midlands research pass and
        # re-verified here 2026-09-21. PIN is the 13-digit id ("0001000100100"), the same
        # form as the county's tax-sale roster.
        #
        # Field semantics checked against sale prices: FAIRMKTVAL is the full current
        # market value; TAXMKTVAL is the CAPPED taxable value (a 1998 purchase at 185,000
        # shows TAXMKTVAL 533,790 against FAIRMKTVAL 1,156,060; a 2025 purchase at
        # 3,600,000 shows both at 3,596,450), so they map to market_value and tax_value.
        # STREET/CITY/STATE/ZIP5 are the owner MAILING block; the SITUS is STRNUM + STRPRE
        # + LOCATE (street name) + STRTYP + STRSUF. DESCR is a legal description, NOT a
        # street ("PH2", "UNIT B"), so it is never used for the address.
        "state": "SC",
        "url": "https://www.gcgis.org/arcgis3/rest/services/GreenvilleNJ/QueryLayers/MapServer/0/query",
        "id_fields": ["PIN"],
        # ROLLBK ADDED 2026-10-20 (rollback_exposure build). Live-verified against this
        # SAME layer (county-wide): nonzero on 8,447 of 244,178 parcels, 1,854/1,902 of every
        # PROPTYPE='AGRICULTURAL' parcel among them, every low-TOTTAX-relative-to-TAXMKTVAL
        # signature a present-use parcel should have. Independently CONFIRMED against the
        # county's own per-parcel bill page (the SAME Details.aspx this project's
        # assessor_cards/greenville_sc.py already fetches for Greenville leads, live
        # 2026-10-20, PIN 0132000100300): its VALUE section prints "Fair Market Value:",
        # "Taxable Market Value:" AND "Total Rollback:" as three separate labelled lines --
        # the county's own name for this figure is literally "Rollback", not a guessed
        # derivation off two generically-named value columns (the NC PTS Cloud trap
        # enrichment_rollback_deferral.py's module docstring warns about). ROLLBK is
        # populated on some non-agricultural PROPTYPE rows too (residential-zoned acreage
        # still under an ag/forestry current-use covenant on the land) -- the real gate is
        # ROLLBK>0 itself, not PROPTYPE, matching the field, not a proxy for it.
        "map": {"owner": ["OWNAM1", "OWNAM2"],
                "address": ["STRNUM", "STRPRE", "LOCATE", "STRTYP", "STRSUF"],
                "owner_mailing": ["STREET", "CITY", "STATE", "ZIP5"],
                "market_value": "FAIRMKTVAL", "tax_value": "TAXMKTVAL",
                "acreage": "TACRES", "living_sqft": "SQFEET", "land_use": "PROPTYPE",
                "sale_price": "SLPRICE", "sale_date": "DEEDDATE", "rollback_tax": "ROLLBK"},
    },
    "Jasper": {
        # ADDED 2026-10-07 (docs/new_sources_2026-10-07_contact_and_facts.md). Jasper sat at
        # 0.5% owner mailing and 0% value on 989 board rows, 816 of them already carrying a
        # parcel id (qPayBill delinquent roll). The county's own parcel site is qPublic, which
        # answers with a Cloudflare challenge (a wall, never automated). This is the COUNTY
        # parcel layer as the City of Hardeeville publishes it on ArcGIS Online: item
        # 43bd2a2f6efa4ddb8c8c6d8379ee2f77, access public, no license text, 20,258 parcels,
        # layer lastEditDate 2025-08-12. A city's copy, so it can trail the county roll by
        # a year: owners who sold since then still show; the source date is in the doc.
        #
        # Field semantics read off a 2,000-row page on 2026-10-07 (shapes and fill counts,
        # no values kept): TaxPIN is the dashed TMS with an embedded space ("081-00 -01-024"
        # shape, the same shape the qPayBill rows carry, so the normalised ids are equal);
        # Expr3 is the owner name; Address1 is a care-of / second-owner line (35% filled) and
        # is left out of the mailing; Address2 is the mailing street (98% start with a house
        # number or PO BOX); Address3 is "CITY ST"; ZipCode is ten digits, a leading 0 then
        # ZIP5 then ZIP4 ("0" + "29927" + "0000"), which _tidy_mailing turns back into a
        # ZIP. StreetNumberE911 + StreetNameE911 is the situs. TotMarketAppr is the market
        # appraisal; Consideration is the deed consideration (sale price). YearBuilt is on
        # 2% of rows, and the cache has no year column, so it is not read.
        #
        # vacant_lot re-check 2026-11-16 (gap_matrix "sourced-not-built" sweep): same miss
        # as Dorchester above -- the 2026-10-29 session claimed Jasper had no parcel_cache
        # file, but this entry was added 2026-10-07. Separately, this item's own ?f=json
        # (both the layer metadata AND a /query call) now answers HTTP 499 "Token
        # Required" (GWM_0003) -- it has gone from the "access public, no license text"
        # state documented above on 2026-10-07 to login-walled as of today. jasper.sqlite
        # (20,258 rows) is therefore now STALE and this source can no longer be refreshed
        # or field-checked for land_use until the item's sharing changes back or a
        # replacement source is found.
        #
        # RE-VERIFIED 2026-11-19 (round 53): still HTTP 499 "Token Required" (GWM_0003) on
        # both the layer metadata (?f=json) and a /query call -- unchanged since 2026-11-16,
        # not a transient blip. jasper.sqlite is still on the OLD (pre-2026-10-07+) schema,
        # missing the improvement_value/year_built/bedrooms/bathrooms/stories/rollback_tax
        # columns later entries carry (confirmed: 11 columns vs Georgetown/Lancaster's 17) --
        # expected, since overwrite-in-place means a county's table shape freezes at
        # whatever refresh_parcel_cache.py last successfully wrote, and this one hasn't run
        # since the wall went up. No replacement Jasper County source found this round
        # (not actively searched for one -- out of scope; see the block after PARCEL_LAYERS
        # closes below for the counties that WERE searched this round). Hard-blocked at the
        # source, not a mapping bug: nothing to fix here without the token wall lifting or a
        # different host being found.
        "state": "SC",
        "url": "https://services6.arcgis.com/UXJOITFCLbn0Ibm0/arcgis/rest/services/Jasper_County_Parcels/FeatureServer/2/query",
        "id_fields": ["TaxPIN"],
        "page_delay_s": 1.7,      # polite: >= 1.6 s between requests to one host
        "map": {"owner": "Expr3",
                "address": ["StreetNumberE911", "StreetNameE911"],
                "owner_mailing": ["Address2", "Address3", "ZipCode"],
                # TotMarketAppr holds the assessed figure in the live cache (a median 4% of the
                # recorded sale price, 2026-12-30): holds_assessed_value keeps it from being read.
                "market_value": "TotMarketAppr",
                "acreage": "TotNumberAcres",
                "sale_price": "Consideration"},
    },
}

#: South Carolina halves of the DUAL_STATE_COUNTIES names (Beaufort, Cherokee, Union, Lee,
#: Anson, Chester). Kept OUT of PARCEL_LAYERS on purpose: PARCEL_LAYERS is keyed by bare county
#: name, and resolve_layer_cfg("Beaufort") with no state must keep returning the NC OneMap
#: config that builds beaufort_nc.sqlite every week. An SC entry there would silently turn the
#: NC refresh into an SC one. These configs are reached only with an explicit state="SC"
#: (resolve_layer_cfg(county, "SC"), refresh_county(county, "SC"),
#: scripts/refresh_parcel_cache.py "Beaufort:SC"), and every one MUST carry state="SC" so the
#: cache lands in <county>_sc.sqlite.
SC_DUAL_LAYERS: dict[str, dict] = {
    "Beaufort": {
        # ADDED 2026-10-07 (docs/new_sources_2026-10-07_contact_and_facts.md). Beaufort SC sat
        # at 0.2% owner mailing on 1,695 board rows; only 25 carry a parcel id, the rest carry
        # a street (SC DEW lien registry, SC UST registry), so this cache earns its keep through
        # the situs-address resolver (scripts/resolve_parcel_from_address.py) as much as through
        # a parcel-id join. County EnerGov service, open, no token, 141,367 parcels,
        # maxRecordCount 10,000, pagination supported; the service iteminfo carries no license
        # text (checked 2026-10-07). GisFile_PIN is the 18-character PIN
        # ("R600 012 00A 0123 0000" shape, the board's own shape). GisFile_Appraised is the full
        # market appraisal (Land + Improvements); GisFile_Capped / Assessed / Taxable are the
        # Act 388 capped and 4%/6% ratio figures and are NOT mapped (tax_value is the ARV
        # fallback). GisFile_ResSquareF is residential heated area (on 56% of a 2,000-row page);
        # SaleDate is "M/D/YYYY" text, SalePrice comma/text, both handled by _map_val.
        "state": "SC",
        "url": "https://gis.beaufortcountysc.gov/server/rest/services/EnerGov/MapServer/1/query",
        "id_fields": ["GisFile_PIN"],
        "page": 5000,             # 29 requests instead of 71 at the default 2,000
        "page_delay_s": 1.7,      # polite: >= 1.6 s between requests to one host
        "map": {"owner": "GisFile_Owner1",
                "address": "GisFile_SitusAddre",
                "owner_mailing": ["GisFile_MailingAdd", "GisFile_City", "GisFile_State",
                                  "GisFile_ZIP"],
                "market_value": "GisFile_Appraised", "acreage": "GisFile_Acres",
                "living_sqft": "GisFile_ResSquareF", "land_use": "GisFile_ClassCode",
                "sale_price": "GisFile_SalePrice", "sale_date": "GisFile_SaleDate"},
    },
    # "Union": REMOVED 2026-12-21 -- this entry (added 2026-11-29, relocated here 2026-12-14)
    # pointed resolve_layer_cfg("Union", "SC") at
    # https://services8.arcgis.com/7YUdLQ8pDBKU1XYI/arcgis/rest/services/Parcels/FeatureServer/4,
    # which is NOT Union County SC's parcel layer: it is Union County, NORTH CAROLINA's.
    # Live-verified three independent ways while chasing gap_matrix's "sourced-not-built"
    # vacant_lot lead for SC Union (the address-based join the prior session's JOIN PROBLEM
    # comment below suggested trying next): (1) every sampled CURR_CITY is a real NC town
    # (Marshville, Oakboro, Concord, Cornelius, Indian Trail, Matthews -- all near Charlotte,
    # none of them in SC), (2) CURR_STATE="NC" on every sampled row, (3) the layer's own
    # spatial reference is wkid 102719 / NC State Plane, not SC's. The 2026-11-29 session that
    # added this never checked CURR_STATE/CURR_CITY before trusting the URL (which it reached
    # by guessing a services8.arcgis.com org, not from the county's own site) -- a live PID/
    # ACCTNO join never caught this because the two schemes genuinely never matched (see the
    # JOIN PROBLEM note that used to live here), so nothing on the board was ever corrupted by
    # it; the address-based join DOES match real addresses (14 of SC Union's 1,554 board rows,
    # Marshville/Wingate/Town-of-Marshville owners among the hits) and would have been the
    # first thing to actually write NC data onto SC rows had it been built as the comment
    # suggested, without first checking CURR_STATE. Removing the entry restores the pre-
    # 2026-11-29 behavior: resolve_layer_cfg("Union", "SC") returns None again, same as before
    # any Union SC parcel layer was known. The county's real GIS presence, unionsc.wthgis.com
    # (WTH tgis platform, dsid=984, confirmed SC data, "\SC\Union\45087parcels.tml"), is still
    # only usable for a bare CAMA ID per the already-documented dead end (no owner/value
    # fields); no working free alternative for SC Union's parcel-level owner/value/sqft data is
    # known as of this writing. scripts/backfill_union_vacant_lot.py's own docstring already
    # flags the join problem; do not fix that script's join by resurrecting this URL --
    # resolve_layer_cfg("Union", "SC") must stay None until a layer that is actually Union
    # County SC's own is found and live-verified by CURR_STATE/CURR_CITY (or county-seat
    # equivalent), not by URL plausibility alone.
    # Put back by mistake in 957bb50ab (2026-12-23, from a copy that predated the removal)
    # and removed again 2026-12-24. Do not restore it.
}

#: DORCHESTER SC, added 2026-10-07 on the owner's decision (licence/terms restrictions cleared
#: by the owner's attorney). LICENCE WORDING, kept here on purpose: the service iteminfo
#: (.../Parcels_Public/MapServer/info/iteminfo) reads "Basic Public data - not to be added to any
#: pay for use locations without prior written approval of Dorchester County Assessor or GIS
#: Director." The board is free and public; if it is ever put behind a paywall, this entry needs
#: that written approval first. Open, no token, 80,111 parcels, maxRecordCount 90,000.
#: FULL_TMS ("003-00-00-037.000") normalises to the board's 14-digit TMS; all 17 Dorchester rows
#: of the 249 big-old tax rows with no mailing matched on it (2026-10-07). No value field exists
#: on this layer. Config as written up in docs/county_breadth_research_2026-09-21.md section 3c.
#:
#: vacant_lot re-check 2026-11-16 (gap_matrix "sourced-not-built" sweep): the 2026-10-29
#: session that scoped this bucket claimed Dorchester had NO parcel_cache file at all --
#: wrong even then, this entry was added 2026-10-07, three weeks earlier (a miss in that
#: session, not drift since). The live host itself is unreachable today (curl exit 28,
#: 20s, 3/3 attempts) so a fresh field list could not be pulled; this layer's own comment
#: above already establishes no value field exists here regardless, so a land_use/
#: improvement-value fallback was never going to be available on this layer either way.
#:
#: rollback_exposure + vacant_lot re-verification, same day, later pass: re-confirmed the
#: above INDEPENDENTLY and live (not from the log or the note above) -- gisportal still
#: timed out (curl exit 28, 25s) at the moment of this second check. Also checked the
#: county's OTHER public GIS host, maps.dorchestercounty.net (scripts/check_dorchester_
#: gis.py's "maps_parcel_public" target, up every day per logs/dorchester_health_check.log
#: including today): its Parcel_PUBLIC FeatureServer/0 answered live with its full 40-field
#: schema -- OBJECTID, TMS13, TMS_DEC, TMS, TMSSUB, E_DATE, E_CODE, GIS_ACREAGE, PLAT_DATE,
#: X_cord, Y_cord, FULL_TMS, created_date, last_edited_date, ACCOUNTNO, FULL_PARCELNO,
#: PARCELNO, JURISDICTION, TAX_DISTRICT, OWNER, CARE_OF, MAILING_ADDRESS, CITY_STATE_ZIP,
#: PARENT_PARCELNO, PROPERTY_LOCATION, TAXED_ACRES, PLAT, LOT, OTHER, SUBDIVISION,
#: SUB_INFO, GRANTOR, GRANTEE, DEED, RECORDING_DATE, SALE_DATE, SALE_PRICE, ZONINGCODE,
#: Shape__Area, Shape__Length -- no land_use/class/property-type field and no value field
#: of any kind (ZONINGCODE is what's allowed on the parcel, not its current use, and this
#: file's own established bar -- see the Greenwood/Aiken/Chester notes elsewhere in this
#: file -- is a field actually confirmed to carry a vacant/improved signal, not a
#: plausible-looking one used blind; not mapped). This is a DIFFERENT ArcGIS item from
#: gisportal's Parcels_Public (no PLAT/SUBDIVISION/GRANTOR on this one, no ZONINGCODE/
#: TAX_DISTRICT on that one), not a mirror of it, so checking it was a genuinely new lead,
#: not a re-check of the same dead host under another name -- it just turns out to carry
#: the same deed/ownership category of field as gisportal's, never a land-use or appraisal
#: one. The same pass also checked rollback_exposure on this county (the OTHER
#: "sourced-not-built" cell in this cluster, 2,080 rows, source tax/property card:
#: dorchestercountyscdelinquenttax.billtrax.com -- a DIFFERENT vendor from qPayBill; see
#: gap_matrix.py's rollback_exposure Spec comment and dorchester_billtrax_delinquent_tax.py
#: for the live BillTrax field-schema check backing that): neither live-reachable GIS host
#: above carries a rollback/ag-deferral field either. NOT added to declined_registry.json
#: for either column, same reasoning as the note above and
#: project_vacant_lot_23county_sc_scoped_2026-10-29.md: gisportal answered fine as recently
#: as 8 days before this check (dorchester_health_check.log), so an outage is not the same
#: claim as "no such field exists and never will" -- a real GIS-side rollback/land-use
#: field could still turn up there once it answers again. Both cells correctly stay
#: sourced-not-built. See memory: project_dorchester_cluster_2026-11-16.md.
PARCEL_LAYERS["Dorchester"] = {
    "state": "SC",
    "url": ("https://gisportal.dorchestercounty.net/hosting/rest/services/General_Data/"
            "Parcels_Public/MapServer/0/query"),
    "id_fields": ["FULL_TMS", "TMS", "PARCELNO"],
    "page_delay_s": 1.7,
    "map": {"owner": "OWNER", "address": "PROPERTY_LOCATION",
            "owner_mailing": ["MAILING_ADDRESS", "CITY_STATE_ZIP"],
            "acreage": "TAXED_ACRES", "sale_price": "SALE_PRICE", "sale_date": "SALE_DATE"},
}

#: ORANGEBURG SC, added 2026-10-09 (top-80 fill group, item 59/27). The county's public Tax Parcel
#: viewer service (item 'Orangeburg County Public Tax Parcel Map', owner account wjeffcoat_oc on
#: ArcGIS Online): open, no token, 62,555 parcels, fields read 2026-10-09. MAPBLOLOT is the TMS in
#: the board's shape ('0001-00-00-001.000'); parcel_id is the CAMA account number. The layer carries
#: NO value, deed, legal or situs field, only owner, owner mailing and calculated acres, so it
#: serves the parcel-id and acreage cells (an owner-name match to a parcel needs this cache) and
#: leaves assessed_value to the county's qPublic viewer (Cloudflare check, a person does that).
#:
#: RE-VERIFIED LIVE 2026-10-20 while chasing gap_matrix's assessed_value/vacant_lot gaps for this
#: county: re-fetched this exact FeatureServer's ?f=json today -- field list is unchanged, still
#: no value/land_use field, confirming the note above still holds. The gap list names
#: "gis2.orangeburgcounty.org" as the source to add; that is a REAL, DIFFERENT host (the county's
#: own on-prem ArcGIS Server, not this AGOL item) that serves CurrentLandUse/FutureLandUse/
#: ComprehensiveLandUse MapServer layers and a CLU_mtc CAMA popup layer (found by reading the AGOL
#: web-map configs behind the county's "CompLandUse_map"/"CurrentLandUse_byParcel_map" items) --
#: but it is DOWN: raw TCP connect times out from the Mac and is refused from the Oracle VM, and
#: its sibling arcserver2.orangeburgcounty.org (old scanned property-card PDFs) is down the same
#: way. county_records_matrix.json already recorded this host as unreachable on 2026-10-07; this
#: confirms it is still down 13 days later from two different networks, not a one-off blip.
#: qPublic (qpublic.schneidercorp.com, Schneider Corp CAMA) is the standard SC alternate for
#: value/land-use and is already flagged in COUNTY_SYSTEMS_REGISTRY.md as CAPTCHA/login-walled;
#: re-confirmed live today (HTTP 403 to a bare request). Net: no reachable field-based source
#: exists for assessed_value or vacant_lot in this county right now. scripts/check_orangeburg_gis.py
#: re-probes the on-prem host; when it comes back up, resume this build from its CurrentLandUse/
#: CLU_mtc layers. A separate, UNVERIFIED lead: the AGOL table AssessorPropCards_ExportTable
#: (FeatureServer/43) lists 107,259 scanned "Tax Cards"/"Old Property Card" PDFs keyed by
#: MAPBLOLOT, 41,240 of them reachable via a SharePoint ShareLink (not the dead county host) --
#: a possible doc-OCR source, but unverified for value/land-use content or currency and not
#: attempted here; flagging for the owner, not building on a guess.
PARCEL_LAYERS["Orangeburg"] = {
    "state": "SC",
    "url": ("https://services2.arcgis.com/bUKn95BqgpYYTnx3/arcgis/rest/services/"
            "Main_Public_Tax_Parcel_Map_WFL1/FeatureServer/0/query"),
    "id_fields": ["MAPBLOLOT", "parcel_id"],
    "page_delay_s": 1.7,
    "map": {"owner": "owner1", "owner_mailing": ["own_street", "own_city", "own_state", "own_zip"],
            "acreage": "CalculatedAcres"},
}

#: GEORGETOWN SC, added 2026-10-19 (heir_estate parcel_cache extension -- see
#: scrapers/counties_sc/sc_heir_estate_parcel_cache.py's module docstring). Not a qPublic/
#: WebTech dead end: a real open ArcGIS MapServer layer behind the county's own EnerGov
#: portal host (county_records_matrix.json's 2026-10-07 GIS read already confirmed
#: owner_field=yes here; that read just never fed a parcel_cache registration). Open, no
#: token, 47,896 parcels verified live 2026-10-19 via returnCountOnly; Owner1/Owner2 are the
#: plain owner-of-record fields (both populated on multi-owner rows, same convention as
#: Barnwell's Name/Name_2). TMS and ParcelID carry the identical dash-separated id
#: ("01-0101-001-00-00") on every row sampled; TMS is listed first because a handful of
#: rows (e.g. a right-of-way sliver) carry TMS with ParcelID null, never the reverse.
#: SaleDate/SalePrice are ArcGIS epoch-ms/raw numeric, handled by this module's existing
#: generic _iso_date/sale_amount normalization -- no county-specific parsing needed.
#:
#: vacant_lot gap check 2026-11-19 (round 53): land_use/improvement_value are 100% NULL in
#: georgetown.sqlite because neither key is mapped below. Live-checked whether that's a
#: missed mapping (.../MapServer/2?f=json): there IS one real unmapped field, LandUseCode
#: (string, length 50) -- 99.1% filled (47,433/47,896, confirmed via returnCountOnly) with
#: genuine county-specific codes (sampled distinct values: "Q100", "N000", "N100", "N804",
#: "Q000", "Q202", "N453"...). But it is a bare alphanumeric CODE, not descriptive text, so
#: _is_vacant_land_use()'s VACANT/VAC wordlist regex can never match it, and it also is NOT
#: all-digit (leading Q/N letter), so it does not pass enrichment_vacant_landuse.py's
#: bare-numeric-DOR-code gate either -- and even if it did, that gate's fallback needs a
#: mapped improvement_value to read, and this layer has NO market/assessed/building-value
#: field of any kind (full 31-field list checked; only TotalLandArea and SalePrice touch
#: money/size at all). The service's own field metadata shows domain: null (no
#: CodedValueDomain), so there is no live-fetchable legend for what Q/N + 3-digit-suffix
#: means, and this project's established rule (see Horry's bare-DOR-code note above) is to
#: NOT guess a code's meaning without a ground-truth check (e.g. Sumter's satellite-imagery
#: sample) -- which this layer's schema cannot even support here, since it carries no
#: structural field (sqft/year_built/bedrooms) to cross-check a guessed "000 = vacant"
#: reading against either. Mapping LandUseCode as-is would be a silent no-op (zero
#: enrichment_vacant_landuse.py stamps, confirmed by walking the function's own logic
#: against these values); a real fix needs either a verified SC DOR use-code legend with
#: live ground-truth sampling, or a different Georgetown source with a dollar value field --
#: neither is a this-round-sized task. NOT a mapping bug; structurally blocked as currently
#: sourced. (Jasper and Lancaster above hit the same two-pattern wall from different angles
#: -- see their own 2026-11-19 notes. Clarendon/Dillon/Union SC source-discovery notes for
#: this same round are directly below, after this entry.)
#: ROUND 71 (2026-11-19, same day): independently re-fetched this layer's full 32-field list
#: live and corroborated the above byte-for-byte (LandUseCode domain: null, no legend; the
#: unmapped Zone field sampled live is a zoning/density code -- R-6, R-1 AC, MR-10, "TOWN OF
#: ANDREWS", etc. -- not a land-use/vacancy flag; no building/improvement-value field exists
#: to fall back on). Formally closed via docs/gap_matrix/declined_registry.json
#: (SC/Georgetown/vacant_lot, confirmed_date 2026-11-19) so gap_matrix.py stops re-flagging
#: this cell as an open "sourced-not-built" opportunity. Re-verify live before reopening.
PARCEL_LAYERS["Georgetown"] = {
    "state": "SC",
    "url": ("https://gis1.georgetowncountysc.org/portal/rest/services/GCGIS_Energov/"
            "MapServer/2/query"),
    "id_fields": ["TMS", "ParcelID"],
    "page_delay_s": 1.7,
    "map": {"owner": ["Owner1", "Owner2"],
            "address": ["StreetNumber", "StreetName"],
            "owner_mailing": ["BillingAddress", "BillingAddress2", "City", "State", "ZipCode"],
            "acreage": "TotalLandArea", "sale_price": "SalePrice", "sale_date": "SaleDate"},
}

#: CLARENDON / DILLON / UNION SC -- vacant_lot breadth round 53 (2026-11-19), source
#: discovery for the 3 SC counties with NO parcel_cache file at all (vs. Georgetown/Jasper/
#: Lancaster just above, which have one but hit the land_use/improvement_value wall noted
#: on each). None of the three got a working PARCEL_LAYERS entry this round:
#:
#: CLARENDON: no county-run GIS findable. www.clarendoncountysc.gov has no GIS/map link
#: anywhere in its homepage nav or /sitemap/ (both fetched live). AGOL search
#: (title:Parcels AND Clarendon, and "Clarendon County" SC broad) returns exactly one
#: county-specific hit: GDIT's "Parcels - SC - Clarendon County", smpesri.scdot.org/arcgis/
#: rest/services/GISMapping/SC_Parcels/MapServer/13 -- the SAME statewide product already
#: in net_new_source_register.md 4.2 as token-walled; re-confirmed live today at every
#: level (service root, layer 13 root, and a layer-13 /query all answer HTTP 499 "Token
#: Required"), so the per-sublayer wall is as real as the parent-service one already on
#: record. No alternative found. DEAD for now.
#:
#: DILLON: same statewide-GDIT sublayer (MapServer/16), same live 499 wall, no county AGOL
#: org/username hit either. BUT the county's own site (dilloncountysc.org ->
#: /departments/gis.php) links a live, NOT token-walled WTH tgis viewer:
#: https://dillonsc.wthgis.com/ (HTTP 200, same vendor/protocol as Union's unionsc.wthgis.com
#: and the existing Williamsburg/Chesterfield WTH ingests elsewhere in this project). This is
#: NOT an ArcGIS FeatureServer -- it is WTH's own getftr.aspx?D=<dsid>&F=<n> feature-index
#: protocol, so it cannot become a PARCEL_LAYERS entry as-is.
#: RESOLVED round 54 (2026-11-19): built as scripts/backfill_dillon_wthgis_vacant_lot.py.
#: Dillon's own parcels dsid is 1042 -- NOT 984 (see the now-corrected caution below) -- read
#: straight off dillonsc.wthgis.com's own root-page "Parcel Tools Menu" JS (the SAME dsid
#: already live in production since round 19 for sc_wthgis_heir_estate.py's owner-name sweep,
#: cross-checked again this round via a direct getftr.aspx field dump: a FULL MarketValue*/
#: TaxValue* family incl. MarketValueBuildingsValue, the exact improvement-value field
#: enrichment_vacant_landuse.py's existing fallback needs, no land_use field, same structural
#: shape as Williamsburg/Chesterfield/Sumter/Barnwell). Live full-county run: 993/1,536 board
#: rows matched (64.6%), 993/993 detail-fetched, 318 read the zero-improvement/real-market-
#: value vacant signature. Cache written (data/parcel_cache/dillon.sqlite, gitignored, rebuild
#: via the script); the actual board fill + vacant_lot stamp happens on the NEXT regular
#: enrich_gis_attrs()/enrichment_vacant_landuse.py pass, same as every other WTH cache here.
#: (Former caution, now superseded: probing dillonsc.wthgis.com with dsid=984 -- Union's own
#: dsid, see below -- returned UNION's own CAMA data back through DILLON's endpoint, proving
#: the dsid keyspace is shared/global across WTH tenants, not tenant-scoped. Dillon's real
#: dsid was never 984; it is 1042, confirmed above by reading DILLON's own page, never
#: assumed from Union's number.)
#:
#: UNION (the SC half -- this belongs in SC_DUAL_LAYERS below, keyed state="SC", NOT here,
#: whenever/if it is ever added): re-confirmed, not re-investigated from scratch. A dedicated
#: 2-sweep enumeration already ran for Union (docs/enumeration_r3/r3_Union.md) and concluded
#: "no server, no org, no useful statewide host... no hosted FeatureServer, no DCAT/open-data
#: catalog anywhere in this county" -- re-checked today: no new AGOL hit changes that, and the
#: same statewide GDIT product is the same 499 wall as Clarendon/Dillon above. That doc's own
#: real leads are both non-ArcGIS: Beacon/qPublic (Schneider Corp; owner-name + sales-by-date +
#: per-parcel detail incl. Class Code/Acres/Year Built, but HTML-only, curl_cffi
#: impersonate=chrome required, plain curl/WebFetch = 403) and the SAME WTH tgis family as
#: Dillon above (unionsc.wthgis.com, dsid 984 = Parcels/CAMA-ID, dsid 992 = ParcelJoin's
#: ~18-19k sequential ParcelID keyspace).
#: NARROWED round 54 (2026-11-19), genuine dead end for THIS platform (not "not built yet"):
#: unionsc.wthgis.com's client (root page + both shared tgisServer2.js/tgisProc2.js files)
#: carries NO Parcel Tools Menu / BasicParcels dsid anywhere -- loadTgis() wires only a Crime
#: Mapper overlay, and addStdMenuItems() (the shared platform function) is generic nav/zoom/
#: print tools only, no parcels item at all; confirmed no per-county custom JS file exists
#: either (scripts/unionCustom*.js variants all 404). custom.aspx itself works on this host
#: (confirms missing-dsid vs. a dead endpoint: DSID=0/omitted -> clean "<err>Error: missing
#: dsid</err>"). dsid=984 and dsid=992 -- round 53's own found values -- were LIVE RE-TESTED
#: this round directly against unionsc.wthgis.com itself (not Dillon's host, avoiding the
#: exact cross-tenant trap above): both respond 200 and both genuinely belong to Union (file
#: title literally "\SC\Union\45087parcels.tml" / "\SC\Union\ParcelJoin.tml"), so they are
#: real and tenant-correct -- but getftr.aspx on EITHER returns only ONE bare field (984:
#: "CAMA ID" -> a TMS string; 992: "ParcelID" -> the same TMS string) with NO owner, address,
#: value, improvement, or land-use data of any kind -- a thin geometry/label JOIN table, not
#: an attribute database. Consistent with this: CustomSearchRequest&SearchType=Name&
#: SearchCriteria=SMITH on either dsid returns zero hits (there is no owner-name field to
#: search). Union's WTH deployment, unlike Dillon/Chesterfield/Marlboro/McCormick/Marion, was
#: apparently never provisioned with the richer "BasicParcels" dataset at all -- a narrower,
#: more final negative than round 53's own "same conclusion as Dillon; needs a bespoke
#: adapter" (Dillon's lead panned out in full this round; Union's superficially similar one
#: does not, for a different and now-confirmed reason). Not chased further: Beacon/qPublic
#: (Schneider Corp, from the enumeration doc above) remains the one real, unexplored lead for
#: Union's actual CAMA attributes, and is a curl_cffi/impersonate project, not a WTH one.
#:
#: RE-CHECKED 2026-12-02 (vacant_lot gap-matrix follow-up, this session): gap_matrix's own
#: latest snapshot (docs/gap_matrix/gap_matrix_2026-12-02.json) still lists SC/Union/vacant_lot
#: as gap_class "sourced-not-built", source "county GIS: services6.arcgis.com", next_action
#: "add the county parcel layer ... to parcel_cache" -- STALE on two independently-checked
#: counts, not assumed:
#:   1. services6.arcgis.com/VLA0ImJ33zhtGEaP is NOT a Union layer -- it is the Buncombe NC/
#:      Oconee SC/Pickens SC counties.multi_year_delinquent_tax org (docs/SOURCE_REGISTER.md).
#:      The cited source is misattributed/boilerplate, not a real per-county check. (Also not
#:      this layer: enrichment_arcgis.py's SC_GIS dict flags Union WAF-403 from its 2026-08-12
#:      round, but that is the OWNER/SITUS resolution path, a different module/purpose/endpoint
#:      than this vacant-lot parcel_cache entry -- a third, unrelated Union reference.)
#:   2. The registration this next_action asks for already happened below, 2026-11-29. Live
#:      re-queried services8.arcgis.com/7YUdLQ8pDBKU1XYI's Parcels/FeatureServer/4 directly
#:      today (not trusting the 2026-11-29 write-up): service root returns clean JSON, no WAF/
#:      403; count=118,059 (unchanged); SQFT=0-or-NULL=27,696 (unchanged, exact match); FMV_IMPRV
#:      =0 on all 118,059 (the trap above is still real); PID/ACCTNO sample ("01006001",
#:      "01009001C") is still the same short alphanumeric scheme; PHYSSTRADD is live and
#:      populated ("8822 NC 742 HWY", "6121 CARPENTER RD" sampled). Nothing has drifted.
#: The real open item, unchanged, is exactly what scripts/backfill_union_vacant_lot.py's own
#: docstring already says: replace the PID/TMS join (zero matches) with an address-based one
#: (PHYSSTRADD vs the board's street_address) -- NOT a parcel_cache registration gap. Not
#: attempted here: building/validating that join needs a live board-data test run, out of
#: scope for a source/enrichment-wiring-only pass.

#: ALLENDALE SC -- vacant_lot round 62 (2026-11-19), NEW county checked on the WTH tgis
#: platform (gap_matrix's sourced-not-built list still named this county's ONLY recorded
#: source as the qPublic-login viewer already declined for condemned/vacancy/vacant/
#: code_enforcement -- vacant_lot itself was never formally declined, so this round tried
#: the SAME WTH-tgis route that worked for Dillon/Chesterfield/Marlboro/McCormick instead of
#: re-confirming the qPublic wall). allendalesc.wthgis.com answers live (HTTP 200, unlike
#: every other untried-SC-county subdomain probed the same round: abbeville/bamberg/
#: edgefield/fairfield/lee/cherokee all connection-refused) -- but it is NOT a parcels/CAMA
#: deployment at all: its root page (title "Allendale, SC Police Dept Map") wires
#: tgisClientInit("Allendale_SC", ...) with a commented-out Crime Mapper overlay
#: (addMenuItem("...","Crime Mapper App",...) and a commented-out dsid=1211 "Live Alerts"
#: layer) and addStdMenuItems() (the shared platform's generic nav/zoom/print tools) --
#: exactly Union's already-documented dead-end signature just above (no Parcel Tools Menu,
#: no BasicParcels dsid anywhere in the client), confirming this county's WTH tenant was
#: provisioned for law-enforcement incident mapping, never for tax/CAMA parcels. See
#: docs/gap_matrix/declined_registry.json (SC/Allendale/vacant_lot) for the registry entry
#: this backs.

#: RICHLAND + KERSHAW SC, added 2026-11-06 (gap_matrix heir_estate/vacant_lot breadth check).
#:
#: NOT the county's own GIS (richlandmaps.com is confirmed -- again, live -- a custom PHP/
#: Leaflet viewer with no ArcGIS REST of any kind, and Kershaw's own ArcGIS Hub portal
#: (kershawcountydataportal) publishes only geometry -- Parcels_view is FID/PRSNTP_ID/
#: taxTotalAc/GlobalID, Addresses_view is a bare address-point layer, neither carries an
#: owner, value or land-use field; both re-confirmed live, see the "NOT ADDED" block above).
#:
#: The REAL source is a THIRD PARTY's public AGOL item: a Fairfield/Kershaw/Richland county
#: BOUNDARY-LINE RE-ESTABLISHMENT survey (owner account on services9.arcgis.com, not either
#: county's own GIS org) that bulk-imported each county's CAMA/tax roll to identify affected
#: parcels. Open, no token, found by searching ArcGIS Online for "title:Parcels AND Kershaw"
#: (the richlandmaps.com and Kershaw Hub leads above dead-ended first). `created_date` ==
#: `last_edited_date` on every row sampled (a single bulk load, not a live-synced feed) at
#: 2025-10-23 (epoch ms 1761243345356) -- a ~1-year-old snapshot, not this project's usual
#: weekly county refresh; acceptable for owner-of-record text by this file's own standard
#: (CACHE_VALUE_MAX_AGE_DAYS only gates market_value/tax_value, not owner), but flagged here
#: for the owner rather than assumed silently fresh. `County` is a clean single-value column
#: on each sublayer (no cross-county bleed between the three). FeatureServer:
#:   https://services9.arcgis.com/RvqSyw3diI7dTKo5/arcgis/rest/services/
#:   Fairfield_Kershaw_Richland_Map_WFL1/FeatureServer -- layer 6 = Richland_Parcels (184,916
#:   rows), layer 7 = Kershaw_Parcels (43,383 rows); maxRecordCount 2000, pagination supported.
#:
#: Richland_Parcels: TMS ("R02700-07-02") is the SAME format richlandmaps.com's own API
#: already uses for li.parcel_id (enrichment_richland_parcel.py), so this cache should key
#: against existing Richland board rows without a format mismatch. NAME1/NAME2 are the owner-
#: of-record + a second heir/C-O line, live-sampled with real decedent hits ("MANIGAULT
#: LOUISE   HEIRS", "CAMPBELL PETER ESTATE") alongside the usual LIFE-ESTATE/REAL-ESTATE/LLC
#: noise the shared _is_decedent/_excluded_row classifiers already filter correctly; a raw
#: `NAME1 LIKE '%ESTATE%' OR LIKE '%HEIR%'` came back 1,523 (before that Python-side
#: refinement). This directly adds the county to SCHeirEstateParcelCache's auto-discovered
#: candidate set (state=="SC" + an "owner" field) -- NOT a contradiction of the 2026-10-29
#: zero-yield finding: that check was against owner text already stamped onto the EXISTING
#: 2,236 Richland board rows (a specific, narrow distress-source subset); this is the full
#: ~185K-parcel county roll, a disjoint, much larger population the board has never read
#: before. Land_Use is a real field name but 100% NULL on every row (confirmed via
#: returnDistinctValues); I_V ('I'/'V'/''/None) looked like a ready-made improved/vacant flag
#: but does NOT reliably correlate with Mkt_Val_Structure being populated (two 'V' rows
#: sampled carried a six-figure structure value) -- not trusted, so vacant_lot is NOT attempted
#: for Richland here (also not asked for in this sweep).
#:
#: Kershaw_Parcels: taxParcelI is the dashed TMS ("003-00-00-048"). taxOwnerNa/taxOwner1/
#: taxOwner2 are owner-of-record + a second heir/C-O line, live-sampled with real decedent
#: hits ("MUNGO TILLMAN HEIRS OF", "SEEGARS BEN S ESTATE") past the same noise; raw count 221.
#: Land_Use is ALSO a real field name that is 100% NULL here (0 of 43,383, confirmed via
#: returnDistinctValues) -- but taxTotalBl (an Integer despite the county's own `taxBuildin`
#: TEXT column sitting right next to it, "Residential"/"Church"/None) is a clean building-
#: value-only field: every sampled row with `taxBuildin` populated carries a matching nonzero
#: taxTotalBl, and every row with `taxBuildin` None carries taxTotalBl == 0 while M_Value stays
#: positive (17,681 rows: taxTotalBl = 0 AND M_Value > 0; 25,187 rows: taxTotalBl > 0) -- the
#: exact "real zero improvement value, real nonzero market value" shape
#: enrichment_vacant_landuse.py's _VALUE_ONLY_NO_LANDUSE fallback already reads for Sumter/
#: Williamsburg. Kershaw is added to that set in enrichment_vacant_landuse.py to turn this on.
PARCEL_LAYERS["Richland"] = {
    "state": "SC",
    "url": ("https://services9.arcgis.com/RvqSyw3diI7dTKo5/arcgis/rest/services/"
            "Fairfield_Kershaw_Richland_Map_WFL1/FeatureServer/6/query"),
    "where": "County='Richland County'",
    "id_fields": ["TMS"],
    "map": {"owner": ["NAME1", "NAME2"], "address": "LOC",
            "owner_mailing": ["ADDRESS1", "ADDRESS2", "CITY", "STATE", "ZIPCODE"],
            "market_value": "Total_Mkt_Val", "tax_value": "Taxable_Value",
            "acreage": "acreage", "sale_price": "SALEPRICE", "sale_date": "SALEDATE"},
}
PARCEL_LAYERS["Kershaw"] = {
    "state": "SC",
    "url": ("https://services9.arcgis.com/RvqSyw3diI7dTKo5/arcgis/rest/services/"
            "Fairfield_Kershaw_Richland_Map_WFL1/FeatureServer/7/query"),
    "where": "County='Kershaw County'",
    "id_fields": ["taxParcelI"],
    "map": {"owner": ["taxOwnerNa", "taxOwner1", "taxOwner2"],
            "address": ["taxLocStre", "taxlocSt1"],
            "owner_mailing": ["taxMailing", "taxMaili2", "taxMailSta", "taxMaili3"],
            "market_value": "M_Value", "tax_value": "taxTaxable",
            "acreage": "taxTotalAc", "improvement_value": "taxTotalBl",
            "sale_price": "taxSalePri", "sale_date": "taxSaleDat"},
}

#: 2026-10-07: property facts the already-downloaded county layers publish and the cache used to
#: drop (field names verified on each layer's ?f=json that day). Merged into each config's map
#: with setdefault, so an existing mapping is never replaced. {"baths": [full, half]} counts a
#: half bath as 0.5. The NC OneMap fallback (nc_onemap_cfg) maps structyear -> year_built for
#: every NC county it serves.
FACT_MAPS: dict[str, dict] = {
    "Gaston": {"year_built": "YEARBLT", "bedrooms": "XBEDRM",
               "bathrooms": {"baths": ["XBATHS", "XHBATHS"]},
               "sale_price": "SALESAMT", "sale_date": "SALEDATE"},
    "McDowell": {"year_built": "structyear", "sale_date": "saledatetx"},
    "Spartanburg": {"year_built": "YearBuilt", "bedrooms": "BedRooms",
                    "bathrooms": {"baths": ["FullBaths", "HalfBaths"]},
                    "stories": "StoryHeight", "sale_date": "SaleDate"},
    "Darlington": {"year_built": "YEAR_BUILT", "bedrooms": "BED"},
    "Greenville": {"bedrooms": "BEDROOMS", "bathrooms": {"baths": ["BATHRMS", "HALFBATH"]}},
    "York": {"year_built": "YearBuilt"},
    "Lexington": {"year_built": "YearBuilt", "bedrooms": "Nbr_Bedroom",
                  "bathrooms": {"baths": ["Nbr_FullBath", "Nbr_HalfBath"]}, "stories": "Stories"},
    "Greenwood": {"year_built": "YearBuilt", "bedrooms": "Bedrooms",
                  "bathrooms": {"baths": ["Bathrooms", "HalfBaths"]}},
    "Barnwell": {"year_built": "Year_Built", "bedrooms": "F__Bedrms", "bathrooms": "F__Baths",
                 "stories": "F__Stories"},
    "Saluda": {"year_built": "SDE.DBO.AssessorData.Year_Built",
               "bedrooms": "SDE.DBO.AssessorData.F__Bedrms",
               "bathrooms": "SDE.DBO.AssessorData.F__Baths",
               "stories": "SDE.DBO.AssessorData.F__Stories"},
    "Chester": {"bedrooms": "Bedrooms", "stories": "Stories"},
}
for _county, _facts in FACT_MAPS.items():
    for _cfg in (PARCEL_LAYERS.get(_county), SC_DUAL_LAYERS.get(_county)):
        if _cfg:
            for _col, _spec in _facts.items():
                _cfg["map"].setdefault(_col, _spec)

# schema columns of the local `parcels` table, in insert order
# OWNER_MAILING IS THE POINT OF THE 2026-09-10 ADDITION. Measured that day: 10 of the 14
# cached county layers publish an owner MAILING address, and this schema had no column for
# it, so every one of them was fetched and thrown away. SC owner contact coverage runs
# 8-18% against NC's 50-89% and the per-county coverage matrix names it the binding
# constraint in every SC county -- while the mailing address sat in a layer already being
# downloaded. sale_price/sale_date are added for the same reason: 9 layers carry them and
# the sold-comp pool has no SC half.
#
# 2026-10-07: year_built / bedrooms / bathrooms / stories. Eleven already-downloaded county
# layers (and the NC OneMap statewide layer, `structyear`) publish them and the refresh threw
# them away for lack of a column (docs/new_sources_2026-10-07_contact_and_facts.md). Old cache
# files without these columns stay readable: lookup_with_tier selects only the columns a file
# has (migration on read), and ensure_columns() adds them in place when a writer needs them.
#: 2026-10-19: `improvement_value`. Horry's land_use field (LandUseCode) is a raw
#: numeric DOR code ("101", "300"...), not text, so enrichment_vacant_landuse.py's
#: VACANT/VAC text matcher can never read it (confirmed live: 167 distinct codes,
#: no published legend found anywhere -- county site, SC DOR, ArcGIS field domains
#: all checked). The SAME layer already carries the improvement-dollar-value field
#: (MarketImprv) the cache was just never selecting: live-verified strong
#: correlation between zero improvement value and genuinely vacant land across
#: every sampled code (100: 99.5% zero-improvement, 300/500/600/700: 96-98%
#: zero-improvement; 101/107, the two largest improved-residential codes: <2%
#: zero-improvement) -- but the CODE NUMBER alone is not reliably a vacant/improved
#: split (113/115/121/134 are mostly-vacant subtypes despite not ending "00"; 109/
#: 112/119/122 are mostly-improved despite also not ending "00"), so this real
#: dollar-value field is used as the ground truth instead of guessing what each
#: numeric code means. General-purpose (not Horry-specific): any county whose
#: `land_use` is a bare digit string gets this treatment in
#: enrichment_vacant_landuse.py if (and only if) its layer maps this column too.
_COLS = ("owner", "address", "owner_mailing", "market_value", "tax_value", "acreage",
         "living_sqft", "land_use", "sale_price", "sale_date",
         "year_built", "bedrooms", "bathrooms", "stories", "improvement_value", "rollback_tax",
         "land_value", "bldg_value")
_NUMERIC = {"market_value", "tax_value", "acreage", "living_sqft",
            "year_built", "bedrooms", "bathrooms", "stories", "improvement_value", "rollback_tax",
            "land_value", "bldg_value"}
#: SQLite type of each schema column (sale_price has always been REAL).
_COL_TYPES = {c: ("REAL" if c in _NUMERIC or c == "sale_price" else "TEXT") for c in _COLS}
#: The table DDL, built from _COLS so a new column cannot be added to one and not the other.
PARCELS_DDL = ("CREATE TABLE parcels(id TEXT, "
               + ", ".join(f"{c} {_COL_TYPES[c]}" for c in _COLS) + ", id_field TEXT)")


_US_STATE_CODES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT "
    "NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split())
_STATE_ZIP_GLUE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2})(\d{5}(?:-?\d{4})?)$")


def _squash(s: str) -> str:
    """Collapse runs of whitespace. Several county layers space-pad fixed-width
    columns INSIDE the value ("CHESTER               SC", "LN      "), and a padded
    address is a different dedupe key from the same address unpadded."""
    return re.sub(r"\s+", " ", s).strip()


#: Jasper SC serves the mailing ZIP as ten digits: a leading 0, ZIP5, then ZIP4 ("0" + "29927"
#: + "0000"). Rewritten only as the LAST token of a line whose previous token is a word (a state
#: code, a state name such as "TEXAS", or a city), never a bare number. Its city line also
#: spells the state "S C" on about 9% of parcels (measured 2026-10-07), joined back to "SC"
#: when the two letters are a real state code.
_ZERO_LED_ZIP10 = re.compile(r"(?<=[A-Za-z.] )0(\d{5})(\d{4})$")
_SPACED_STATE_BEFORE_ZIP10 = re.compile(r"(?<![A-Za-z0-9])([A-Z]) ([A-Z]) (?=0\d{9}$)")


def _tidy_mailing(s: str) -> str:
    """Florence serves the city/state/zip line as "LYNCHBURG            SC29080" (state
    glued to the ZIP). Insert the missing space, but only when the glued token is a
    real two-letter US state code at the very end of the string. Jasper's ten-digit
    "0"+ZIP5+ZIP4 is turned back into ZIP5 (or ZIP5-ZIP4 when the +4 is not 0000)."""
    sp = _SPACED_STATE_BEFORE_ZIP10.search(s)
    if sp and sp.group(1) + sp.group(2) in _US_STATE_CODES:
        s = s[:sp.start()] + sp.group(1) + sp.group(2) + " " + s[sp.end():]
    z = _ZERO_LED_ZIP10.search(s)
    if z:
        plus4 = "" if z.group(2) == "0000" else f"-{z.group(2)}"
        return s[:z.start()] + f"{z.group(1)}{plus4}"
    m = _STATE_ZIP_GLUE.search(s)
    if m and m.group(1) in _US_STATE_CODES:
        return s[:m.start()] + f"{m.group(1)} {m.group(2)}"
    return s


def _num(val) -> "float | None":
    """A source cell as a float, tolerating comma thousands separators and a leading
    currency sign (Calhoun/Hampton serve "4,229,310"). None when it is not a number."""
    if val is None or isinstance(val, bool):
        return None
    try:
        cleaned = val.replace(",", "").replace("$", "").strip() if isinstance(val, str) else val
        f = float(cleaned)
    except (ValueError, TypeError):
        return None
    return None if f != f else f


def _map_val(rec: dict, col: str, spec):
    """Resolve one schema column from a source row. `spec` is a source field name,
    or a LIST of fields joined with spaces (for split situs like STREETNUM+STREETNAME),
    or a dict {"sum": [f1, f2]} for a NUMERIC column the county publishes as two parts
    (Chester serves land and building appraisals in separate fields), or None (column
    not available for this county). Numeric columns are coerced to float."""
    if spec is None:
        return None
    if isinstance(spec, dict):
        if col not in _NUMERIC:
            return None                # a sum is only meaningful for a number column
        if "baths" in spec:
            # {"baths": [full, half]}: full baths + 0.5 per half bath (Gaston XBATHS/XHBATHS,
            # Spartanburg FullBaths/HalfBaths, ...). None when the full count is missing or 0.
            flds = list(spec.get("baths") or ())
            full = _num(rec.get(flds[0])) if flds else None
            if not full or full <= 0:
                return None
            half = _num(rec.get(flds[1])) if len(flds) > 1 else None
            return full + 0.5 * (half if half and half > 0 else 0.0)
        total = None
        for f in spec.get("sum") or ():
            n = _num(rec.get(f))
            if n is not None:
                total = (total or 0.0) + n
        return total if total and total > 0 else None
    if isinstance(spec, list):
        parts = []
        for f in spec:
            v = rec.get(f)
            s = "" if v is None else str(v).strip()
            if s and s not in ("0", "0.0"):
                parts.append(s)
        val = _squash(" ".join(parts)) or None
        if val and col == "owner_mailing":
            val = _tidy_mailing(val)
    else:
        val = rec.get(spec)
        # Strip here too. The LIST branch above strips every part, but a single-field
        # spec did not, so a layer that space-pads its columns stored the padding:
        # Colleton serves "1809 MITCHELL ST" with 24 trailing spaces. A padded address
        # is a different dedupe key from the same address unpadded, and it exports and
        # prints with the padding intact.
        if isinstance(val, str):
            val = _squash(val) or None
    if col in _NUMERIC and val not in (None, ""):
        try:
            # Calhoun (found 2026-09-15) serves Tot_Market_Appr/Sale_Price as
            # comma-formatted strings ("15,700"), which plain float() rejects
            # outright -- silently dropping every value field on that layer to
            # None. Strip thousands-separator commas and a leading currency
            # sign before parsing; harmless on every other county's plain
            # numeric strings, which have neither.
            cleaned = val.replace(",", "").replace("$", "").strip() if isinstance(val, str) else val
            return float(cleaned)
        except (ValueError, TypeError):
            return None
    if col == "sale_date" and val not in (None, ""):
        return _iso_date(val)
    return val


def _iso_date(val):
    """ArcGIS esriFieldTypeDate comes back as epoch MILLISECONDS, so York's
    DateSold would have been stored as the literal string '1747267200000' — a
    date field holding a 13-digit number, which every consumer would either
    render raw or silently fail to parse. Text date fields (Anderson's
    `saledatetx`) pass through untouched.

    Negative values are real: they are pre-1970 sales, which is ordinary for
    long-held property, so they convert rather than being dropped as bad data.
    """
    if isinstance(val, bool):
        return None
    n = None
    if isinstance(val, (int, float)):
        n = val
    elif isinstance(val, str) and val.strip().lstrip("-").isdigit():
        n = int(val.strip())
    if n is None:
        return val.strip() if isinstance(val, str) else val   # text date — leave the value, trim padding
    # Don't gate on magnitude: epoch-ms for a sale in the few years BEFORE 1970 is
    # a small negative number, and long-held property makes those ordinary. Gate on
    # whether the RESULT is a plausible sale year instead.
    if 1850 <= n <= 2100:
        return None                     # a bare year; Jan 1 of it would be invented
    # 0 is ArcGIS's universal null-date placeholder and small junk values land on
    # it too, so anything within ~4 months of the epoch is refused. That forfeits
    # only sales in late 1969 / early 1970 — vanishingly rare — and in exchange no
    # row ever gets a fabricated 1970-01-01 sale date.
    if abs(n) < 10 ** 10:
        return None
    try:
        d = datetime.fromtimestamp(n / 1000, tz=timezone.utc).date()
    except (OverflowError, OSError, ValueError):
        return None
    return d.isoformat() if 1850 <= d.year <= 2100 else None


def _norm_id(v) -> str:
    # whole-number floats (ArcGIS often returns internal PKs as 122973.0) -> "122973",
    # so they match a board id stored as "122973" instead of corrupting to "1229730".
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v or "")
    # drop a trailing .0 ONLY from a PURE float-string ("122973.0"); never from a punctuated
    # parcel number like a Spartanburg GISParcelNumber "1234-56-7890.00" (those zeros are real).
    if re.fullmatch(r"\d+\.0+", s):
        s = s[: s.index(".")]
    return re.sub(r"[^0-9a-z]", "", s.lower())


# --- junk parcel ids (2026-12-28) ------------------------------------------------------------
# NC OneMap writes the county's FIPS code ("37013", "370130000000000", "370959999999999") into
# parno for a polygon that has no parcel number, and several layers use runs of 0 or 9. Indexed
# as ids they put hundreds (one county: half the cache) of unrelated parcels under one key.
_ZERO_NINE_RE = re.compile(r"^(0+|9{5,})$")
_NC_FIPS_JUNK_RE = re.compile(r"^37(0\d\d|1\d\d)(0*|9*)$")
_DOMINANT_MIN_ROWS = 200
_DOMINANT_SHARE = 0.05


def is_placeholder_id(v, *, nc_fips: bool = True) -> bool:
    """True for a value that names no parcel: blank, all zeros, five or more nines, or (nc_fips)
    an NC FIPS county code padded with zeros or nines. Pass nc_fips=False for a county's own
    layer, whose 5 digit internal ids can legitimately equal a FIPS code."""
    n = _norm_id(v)
    if not n or _ZERO_NINE_RE.match(n):
        return True
    return bool(nc_fips and _NC_FIPS_JUNK_RE.match(n))


def junk_id_cache_reason(rows, *, nc_fips: bool = True) -> Optional[str]:
    """Why a set of cache rows (id first) must not replace a cache, or None when it may."""
    counts: dict[str, int] = {}
    total = 0
    for row in rows:
        counts[row[0]] = counts.get(row[0], 0) + 1
        total += 1
    bad = sum(n for k, n in counts.items() if is_placeholder_id(k, nc_fips=nc_fips))
    if bad:
        return f"{bad} rows under a placeholder parcel id"
    if counts:
        top = max(counts.values())
        if top >= _DOMINANT_MIN_ROWS and top / total >= _DOMINANT_SHARE:
            return f"one parcel id on {top} of {total} rows"
    return None


def _uses_onemap(cfg: dict | None) -> bool:
    return bool(cfg) and cfg.get("url") == NC_ONEMAP_URL


def _id_variants(v) -> set[str]:
    """Every normalized form a parcel id might appear as, so a 15-digit board PIN
    matches a 10-digit layer PIN and vice-versa (the padded/bare split from dedupe.py)."""
    n = _norm_id(v)
    if not n:
        return set()
    out = {n}
    if len(n) == 15 and n.endswith("00000"):
        out.add(n[:10])                 # 963470749800000 -> 9634707498
    elif len(n) == 10 and n.isdigit():
        out.add(n + "00000")            # 9634707498 -> 963470749800000
    return out


# --- lookup-side id tolerance (2026-09-21) -------------------------------------------------
# _id_variants above is ALSO what refresh_county indexes a cache with, so it must stay
# exactly as built. The two forms below are applied ONLY when reading, in lookup(), and only
# after every exact form has missed, so they can add hits but never change an existing one.
#
#   zero_suffix  a delimited all-zero tail is the "no sub-parcel" marker, i.e. the SAME
#                parcel as the bare id: Darlington "052-00-02-212.000", Anderson
#                "151-06-01-006-000", Forsyth "6844-24-1309.000". The cache holds the bare
#                10-digit form, the board id normalises to 13 digits, so it never matched.
#   zero_pad     a 10+ digit all-numeric PIN written with a different count of trailing
#                zeros than the layer uses: Harnett/Watauga/Transylvania "0546-74-1638" vs
#                "0546741638000", Pender 13 vs 14 digits, Lee 10 vs 12. Bounded to 6 zeros,
#                to ids of 10+ digits (variable-length 5-7 digit internal ids such as
#                Rutherford's Parcel_Number are excluded: "616146" and "6161460" are two
#                different parcels there), and to an UNAMBIGUOUS answer (every candidate row
#                must be the same owner + address + mailing, else no hit).
#
# A sub-parcel with a NON-zero suffix (".01", " 001", "A") is deliberately NOT resolved to its
# parent: the parent's owner and situs can belong to a different lot.
_ZERO_TAIL_RE = re.compile(r"^(.*\d)[.\-\s]+0+$")
_ZERO_PAD_MAX = 6
_ZERO_PAD_MIN_LEN = 10


def _lookup_candidates(v) -> list[tuple[str, str]]:
    """Ordered (normalized id, tier) pairs to try when reading a cache. Tier is 'exact'
    (what _id_variants always produced), 'zero_suffix' or 'zero_pad'."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(k: str, tier: str) -> None:
        if k and k not in seen:
            seen.add(k)
            out.append((k, tier))

    n = _norm_id(v)
    if not n:
        return out
    add(n, "exact")
    for k in sorted(_id_variants(v)):
        add(k, "exact")

    bases: list[str] = []
    s = str(int(v) if isinstance(v, float) and v.is_integer() else (v or "")).strip()
    while True:
        m = _ZERO_TAIL_RE.match(s)
        if not m:
            break
        s = m.group(1)
        base = _norm_id(s)
        if len(base) >= 9 and len(base) >= len(n) - 4:
            bases.append(base)
            for k in sorted(_id_variants(base)):
                add(k, "zero_suffix")

    for base in [n] + bases:
        if len(base) < _ZERO_PAD_MIN_LEN or not base.isdigit():
            continue
        for z in range(1, _ZERO_PAD_MAX + 1):
            add(base + "0" * z, "zero_pad")
            if base.endswith("0" * z) and len(base) - z >= _ZERO_PAD_MIN_LEN:
                add(base[:-z], "zero_pad")
    return out


#: County names that exist in BOTH NC and SC. A cache keyed on the bare name
#: would serve NC Cherokee parcels to SC Cherokee listings and vice versa —
#: wrong owner, wrong address, silently, on a board people bid money off. For
#: these names the state is part of the filename and lookup() REFUSES to guess.
DUAL_STATE_COUNTIES = frozenset({"Cherokee", "Union", "Lee", "Beaufort", "Anson", "Chester"})


def _db_path(county: str, state: str | None = None) -> Path:
    stem = county.lower().replace(" ", "_")
    if county in DUAL_STATE_COUNTIES:
        st = (state or "").strip().upper()
        if st not in ("NC", "SC"):
            raise ValueError(
                f"{county} exists in both NC and SC — a state ('NC'/'SC') is required "
                f"to name its cache, got {state!r}")
        stem = f"{stem}_{st.lower()}"
    return CACHE_DIR / f"{stem}.sqlite"


# Freshness bound for VALUE fields specifically (market_value/tax_value).
#
# PROVEN STALE 2026-10-02 (Buncombe, see docs/HANDOFF.md): refresh_parcel_cache.py
# does a full, completeness-gated rebuild every run (scripts/refresh_parcel_cache.py,
# weekly Sun 4am per project cadence) — so this is NOT a broken-refresh bug, every
# county cache really is at most ~1 refresh cycle old. The problem is that a county's
# OWN published VALUE fields can move between refreshes (a reappraisal cycle lands,
# an appeal posts, a correction syncs TaxValue to TotalMarketValue) while owner /
# address / sqft / acreage essentially never do on that timescale. Live-verified:
# Buncombe parcel 9608108745 (owner CONNER RICKEY DEWAYNE) cached market_value=
# 269400/tax_value=72600 from the 2026-09-27 refresh, but the live
# gis.buncombecounty.org property_bc_dis/MapServer/1 service returns
# TotalMarketValue=AppraisedValue=TaxValue=130600 for the SAME parcel today — a
# 1.80x overstatement riding straight onto the board via enrichment_arcgis.py's
# cache fast path, which previously trusted market_value/tax_value from the cache
# with NO freshness check at all, unlike every other field that path can fill.
# A 60-of-1,176 live population sample (Buncombe tax-delinquency leads, 2026-10-02)
# found 39/41 owner-matched rows overstated at a tight median ratio of 1.78x —
# consistent with this exact mechanism, not random noise.
#
# `CACHE_VALUE_MAX_AGE_DAYS` bounds how old a cache snapshot may be before its
# market_value/tax_value are trusted at all; `cache_is_stale()` is the single
# predicate every value-trusting caller should check. Owner/address/sqft/acreage are
# NOT gated by this — those fields' cost of staleness is far lower than a dollar
# figure a bid decision gets made against, and gating them too would silently regress
# the ~6.8h-saved fast path's whole purpose for a staleness class that does not apply
# to them.
CACHE_VALUE_MAX_AGE_DAYS = 10.0   # weekly (7-day) cadence + slack for one missed run


def cache_age_days(county: str, state: str | None = None) -> Optional[float]:
    """Age in days of this county's cached snapshot (file mtime), or None if no
    cache exists for it (or the name needs a state and none was given)."""
    try:
        p = _db_path(county, state)
    except ValueError:
        return None
    if not p.exists():
        return None
    return (time.time() - p.stat().st_mtime) / 86400.0


def cache_is_stale(county: str, state: str | None = None,
                    max_age_days: float = CACHE_VALUE_MAX_AGE_DAYS) -> bool:
    """True when this county's cache is older than `max_age_days`, or missing
    entirely. Callers that publish market_value/tax_value from the cache should
    skip doing so (falling through to a live query instead) when this is True."""
    age = cache_age_days(county, state)
    return age is None or age > max_age_days


def cached_counties() -> set[str]:
    out = set()
    for c in PARCEL_LAYERS:
        if c in DUAL_STATE_COUNTIES:
            if any(_db_path(c, st).exists() for st in ("NC", "SC")):
                out.add(c)
        elif _db_path(c).exists():
            out.add(c)
    return out


#: NC counties eligible for the statewide OneMap fallback. All 100 real NC
#: counties, including the four whose name also exists in South Carolina.
#:
#: THE ORIGINAL VERSION OF THIS COMMENT excluded Beaufort, Cherokee, Lee and
#: Union outright: the parcel cache used to be keyed by county NAME with no
#: state, so an NC fallback on a shared name could let an SC lead silently read
#: NC parcel data. That was the right call at the time.
#:
#: FIXED 2026-09-14, and these four added back. _db_path/lookup/nc_onemap_cfg
#: now all require and thread an explicit state for DUAL_STATE_COUNTIES names --
#: a lookup with no state raises or returns None rather than guessing (see
#: test_parcel_cache_state_aware.py) -- and nc_onemap_cfg tags state="NC", so a
#: refresh writes lee_nc.sqlite, never lee.sqlite. With the collision closed at
#: the storage layer, excluding real NC counties was pure loss: Anson (already
#: enabled) had been silently failing to build its cache this whole time,
#: because nc_onemap_cfg omitted the state tag until this same fix. Lee,
#: Cherokee, Union, Beaufort are real NC counties too (35K-118K parcels each on
#: the statewide layer, verified live) and are now enabled on the same basis.
#: SC's halves of these names keep whatever dedicated config they have,
#: unaffected -- a lookup for the SC side still requires state="SC" and cannot
#: reach the NC cache built here.
#:
#: Chester is NOT added: NC has no Chester county -- the statewide layer
#: returns 0 rows for cntyname='Chester', confirmed live. Adding it would build
#: an empty cache that reads as "checked, found nothing" instead of "not a
#: county that exists".
_NC_COUNTY_NAMES = {
    "Alamance", "Alexander", "Alleghany", "Anson", "Ashe", "Avery",
    "Beaufort", "Cherokee", "Lee", "Union",
    "Bertie", "Bladen", "Brunswick", "Buncombe", "Burke", "Cabarrus",
    "Caldwell", "Camden", "Carteret", "Caswell", "Catawba", "Chatham",
    "Chowan", "Clay", "Cleveland", "Columbus", "Craven", "Cumberland",
    "Currituck", "Dare", "Davidson", "Davie", "Duplin", "Durham",
    "Edgecombe", "Forsyth", "Franklin", "Gaston", "Gates", "Graham",
    "Granville", "Greene", "Guilford", "Halifax", "Harnett", "Haywood",
    "Henderson", "Hertford", "Hoke", "Hyde", "Iredell", "Jackson",
    "Johnston", "Jones", "Lenoir", "Lincoln", "Macon", "Madison",
    # "McDowell", NOT "Mcdowell" — this list was built with .title(), which is the
    # third time that call has silently broken a Mc- county here. The board spells
    # it McDowell, so the membership test below missed it and the OneMap fallback
    # never fired for McDowell's 1,772 rows. resolve_layer_cfg now also matches
    # case-insensitively so a future .title() cannot re-break it.
    "Martin", "McDowell", "Mecklenburg", "Mitchell", "Montgomery", "Moore",
    "Nash", "New Hanover", "Northampton", "Onslow", "Orange", "Pamlico",
    "Pasquotank", "Pender", "Perquimans", "Person", "Pitt", "Polk",
    "Randolph", "Richmond", "Robeson", "Rockingham", "Rowan", "Rutherford",
    "Sampson", "Scotland", "Stanly", "Stokes", "Surry", "Swain",
    "Transylvania", "Tyrrell", "Vance", "Wake", "Warren", "Washington",
    "Watauga", "Wayne", "Wilkes", "Wilson", "Yadkin", "Yancey",
}

#: NC OneMap statewide parcels. ONE service, all 100 NC counties, 5,938,900 parcels --
#: verified live 2026-09-10. It carries the two layers the coverage matrix says are thin:
#:
#:   CONTACT   mailadd / munit / mcity / mstate / mzip  = the OWNER MAILING ADDRESS,
#:             populated at 99.6-100% in every NC footprint county measured:
#:               Buncombe 134,741/134,741   Gaston 117,252/117,211
#:               Henderson 75,373/75,373    Rutherford 57,599/57,580
#:               Cleveland 59,964/59,790    Burke 59,374/59,350
#:               Lincoln 56,862/56,862      McDowell 33,449/33,449
#:               Transylvania 31,755/31,755 Polk 18,211/18,063  Mitchell 17,671/17,270
#:             = 662,251 footprint parcels, essentially all of them contactable.
#:   VALUE     parval / landval / improvval, plus saledate, structyear and gisacres.
#:
#: This matters most for BUNCOMBE, LINCOLN and TRANSYLVANIA: their dedicated county layers
#: publish NO mailing field at all, so ~223,000 footprint parcels had no owner mailing
#: available anywhere until this.
NC_ONEMAP_URL = ("https://services.nconemap.gov/secure/rest/services/"
                 "NC1Map_Parcels/FeatureServer/1/query")

#: NC counties whose dedicated layer already carries an owner mailing field. For these the
#: dedicated layer wins -- it is the county's own data and usually richer (heated sqft,
#: condition codes) than the statewide aggregate.
_NC_DEDICATED_WITH_MAILING = {"Rutherford", "Henderson", "Burke", "McDowell", "Cleveland",
                              "Gaston", "Mitchell", "Polk"}


def nc_onemap_cfg(county: str) -> dict:
    """A parcel-cache config for any NC county, served off the statewide layer.

    MUST tag state="NC". Anson, Lee, Cherokee, Union, Beaufort, Chester exist in
    BOTH NC and SC (DUAL_STATE_COUNTIES), and _db_path() requires an explicit
    state for those names to avoid writing a cache neither state can trust.
    Found broken 2026-09-14: this dict omitted "state" entirely, so
    refresh_county's _db_path(county, cfg.get("state")) call raised for Anson --
    the one dual-state county that WAS enabled in _NC_COUNTY_NAMES -- and its
    cache silently never built. The raise was correct behaviour for the missing
    tag; the missing tag itself was the bug.
    """
    return {
        "url": NC_ONEMAP_URL,
        "state": "NC",
        "where": f"cntyname='{county}'",
        "id_fields": ["parno", "altparno", "nparno"],
        "map": {"owner": "ownname", "address": "siteadd",
                "owner_mailing": ["mailadd", "munit", "mcity", "mstate", "mzip"],
                "market_value": "parval",  # tax_value was landval (land only; audit 2026-10-09)
                # the split, kept apart (burndown R29). bldg_value, not improvement_value: the
                # vacant-lot reader acts on improvement_value and this layer's zeros are unproven
                "land_value": "landval", "bldg_value": "improvval",
                "acreage": "gisacres", "land_use": "parusedesc",
                "sale_price": None, "sale_date": "saledatetx",
                "year_built": "structyear"},
    }


def resolve_layer_cfg(county: str, state: str | None = None) -> dict | None:
    """Dedicated county layer first, NC OneMap as the statewide fallback.

    The fallback only applies to counties that have no dedicated config, or whose
    dedicated config publishes no mailing address -- Buncombe, Lincoln and Transylvania
    are the three footprint counties in that position.

    `state` matters only for the DUAL_STATE_COUNTIES names. state="SC" on one of them reads
    SC_DUAL_LAYERS (None when that name has no SC config yet; the NC OneMap fallback is never
    handed to an SC caller). With no state, or state="NC", the answer is exactly what it
    always was, so the weekly NC refresh of Beaufort/Cherokee/Lee/Union is unchanged.
    """
    st = (state or "").strip().upper()
    if st == "SC":
        dual = {k.lower(): k for k in DUAL_STATE_COUNTIES}.get((county or "").strip().lower())
        if dual:
            return SC_DUAL_LAYERS.get(dual)
    cfg = PARCEL_LAYERS.get(county) or _layer_cfg_ci(county)
    if cfg and (cfg.get("map", {}).get("owner_mailing") or county in _NC_DEDICATED_WITH_MAILING):
        return cfg
    canon = _nc_name_ci(county)
    if canon:
        return nc_onemap_cfg(canon)
    return cfg


_NC_NAMES_CI = None
_LAYERS_CI = None


def _nc_name_ci(county: str) -> str | None:
    """Case-insensitive NC-county match, returning the CANONICAL spelling.

    Exists because "McDowell".title() is "Mcdowell" and that mistake has now been
    made three separate times in this codebase. Matching on the lowercased name
    means the next one costs nothing.
    """
    global _NC_NAMES_CI
    if _NC_NAMES_CI is None:
        _NC_NAMES_CI = {n.lower(): n for n in _NC_COUNTY_NAMES}
    return _NC_NAMES_CI.get((county or "").strip().lower())


def _layer_cfg_ci(county: str) -> dict | None:
    global _LAYERS_CI
    if _LAYERS_CI is None:
        _LAYERS_CI = {k.lower(): v for k, v in PARCEL_LAYERS.items()}
    return _LAYERS_CI.get((county or "").strip().lower())


def _src_fields(id_fields, spec_map) -> str:
    """Comma-joined outFields for a layer: its id fields plus every field any map spec
    names. A spec is a field name, a LIST of fields (split situs), or a {"sum": [...]}
    dict (numeric column published in parts)."""
    src: set[str] = set(id_fields)
    for spec in spec_map.values():
        if isinstance(spec, dict):
            src.update(spec.get("sum") or ())
            src.update(spec.get("baths") or ())
        elif isinstance(spec, list):
            src.update(spec)
        elif spec:
            src.add(spec)
    return ",".join(sorted(src))


async def _download_rows(base: str, where: str, out_fields: str, page: int | None = None,
                         delay_s: float = 0.0, keyset: str | None = None):
    """Count-verified bulk download of one ArcGIS layer. Returns (rows, expected).

    COUNT-DRIVEN pagination: keep pulling until we've collected `exp` rows. Advance by
    the actual number returned (some servers return < _PAGE per page), and retry a page
    up to 3x on a transient empty/error response instead of ending the loop early (which
    is what silently truncated Burke @30k / Laurens @22.9k on the first pass).
    Raises RuntimeError("count: ...") when the expected count cannot be read.

    `delay_s` (a config's "page_delay_s") sleeps that long before every request after the
    count, so a county host sees at most one request per `delay_s` seconds. Every attribute
    dict goes through sensitive_fields.drop_sensitive as it is read, on top of the explicit
    outFields list, so a column that looks like an SSN, licence number or birth date never
    reaches memory past this point whatever a layer starts publishing.

    `keyset` (a config's "keyset": the layer's ObjectID field) pages by "id > last seen"
    instead of resultOffset, for servers that fail on deep offsets.
    """
    from .http_client import get_text
    # A STATEWIDE layer needs a per-county filter. NC OneMap publishes all 5,938,900 NC
    # parcels in one service, so its config carries where=cntyname='<County>' and the
    # count check and every page must both use it -- counting 5.9M and paging one county
    # would never terminate.
    where_q = quote(where, safe="")
    # expected count first (completeness check)
    try:
        exp = json.loads(await get_text(f"{base}?where={where_q}&returnCountOnly=true&f=json",
                                        timeout=40, impersonate=True)).get("count")
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"count: {str(e)[:80]}") from e

    rows, offset, empties, last = [], 0, 0, None
    if keyset:
        out_fields = f"{out_fields},{keyset}"
    while exp is None or len(rows) < exp:
        url = (f"{base}?where={where_q}&outFields={out_fields}&returnGeometry=false"
               f"&resultOffset={offset}&resultRecordCount={page or _PAGE}&f=json")
        if keyset:
            w = where if last is None else f"({where}) AND {keyset}>{last}"
            url = (f"{base}?where={quote(w, safe='')}&outFields={out_fields}&returnGeometry=false"
                   f"&orderByFields={keyset}&resultRecordCount={page or _PAGE}&f=json")
        if delay_s:
            await asyncio.sleep(delay_s)
        try:
            data = json.loads(await get_text(url, timeout=90, impersonate=True))
            feats = data.get("features") or []
        except Exception:  # noqa: BLE001 — transient; retry this same offset
            feats = []
        if not feats:
            empties += 1
            if empties >= 3:
                break            # genuinely no more rows at this offset — stop
            continue
        empties = 0
        rows.extend(drop_sensitive(f.get("attributes") or {}) for f in feats)
        offset += len(feats)     # advance by what we actually got, not a fixed page size
        if keyset:
            nxt = (feats[-1].get("attributes") or {}).get(keyset)
            if nxt is None or (last is not None and nxt <= last):
                break            # no progress: the completeness gate rejects the download
            last = nxt
        if offset > 3_000_000:
            break
    return rows, exp


def _complete(rows, exp) -> bool:
    """COMPLETENESS GATE: never replace the cache with a short download."""
    return exp is not None and abs(len(rows) - exp) <= max(2, int(exp * 0.001))


def _unit_key(unit) -> tuple:
    """Sort key that puts a parcel's own street address ahead of an apartment row.

    "No unit" sorts first; otherwise the lowest unit wins, compared naturally so unit
    "2" precedes "10". Horry publishes one address point per unit (242,675 points), and
    a parcel-level situs must be the building's address, not "APT 4118"'s.
    """
    u = "" if unit is None else str(unit).strip()
    if u.lower() in ("", "0", "none", "null", "nan"):
        return (0, ())
    parts = re.split(r"(\d+)", u.lower())
    return (1, tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p))


def build_address_overlay(rows, ocfg: dict) -> dict[str, tuple]:
    """Index a SITUS-ADDRESS layer by every normalized id variant of its parcel key.

    Some counties publish the parcel polygon and the situs on DIFFERENT layers, keyed
    by the same PIN/TMS: Horry's parcel layer (MapServer/24) has no address field at all
    while layer 22 carries 242,675 address points keyed by PIN and TMS, and Charleston's
    parcel layer has none while its address points carry PID. The primary parcel layer
    was cached and its situs thrown away, leaving those counties' leads without one.

    Returns {id_variant: (unit_key, address)}. When several points share a parcel the
    smallest (unit_key, address) wins, so the choice is deterministic and prefers the
    row with no unit / the lowest unit.
    """
    spec = ocfg["address"]
    ufield = ocfg.get("unit")
    idx: dict[str, tuple] = {}
    for r in rows:
        addr = _map_val(r, "address", spec)
        if not addr:
            continue
        cand = (_unit_key(r.get(ufield)) if ufield else (0, ()), addr)
        for f in ocfg["id_fields"]:
            for k in _id_variants(r.get(f)):
                cur = idx.get(k)
                if cur is None or cand < cur:
                    idx[k] = cand
    return idx


def overlay_address(keys, overlay) -> "str | None":
    """Best overlay address for a parcel known under `keys` (any id variant), or None."""
    best = None
    for k in keys:
        cand = overlay.get(k)
        if cand is not None and (best is None or cand < best):
            best = cand
    return best[1] if best else None


#: Counties whose PARCEL_LAYERS "url" is NOT an ArcGIS /query endpoint (it is the
#: source platform's own homepage, kept for provenance) -- refresh_county's generic
#: ArcGIS downloader would just fail against it every week. Each has its own
#: dedicated ingest script instead; see that county's PARCEL_LAYERS comment.
_WTH_SOURCED = frozenset({"Williamsburg"})


async def refresh_county(county: str, state: str | None = None) -> dict:
    """Bulk-download + verify + replace the cache for one county. Returns a status dict.
    `state="SC"` selects the SC half of a DUAL_STATE_COUNTIES name (SC_DUAL_LAYERS)."""
    cfg = resolve_layer_cfg(county, state)
    if not cfg:
        return {"county": county, "ok": False, "error": "no config"}
    if county in _WTH_SOURCED:
        return {"county": county, "ok": False,
                "error": "WTH tgis-sourced county -- refresh via "
                         "scripts/ingest_williamsburg_wthgis_parcels.py, not the "
                         "generic ArcGIS downloader"}
    base = cfg["url"]
    out_fields = _src_fields(cfg["id_fields"], cfg["map"])
    delay = float(cfg.get("page_delay_s") or 0.0)
    t0 = time.time()
    try:
        rows, exp = await _download_rows(base, cfg.get("where", "1=1"), out_fields, cfg.get("page"),
                                         delay_s=delay, keyset=cfg.get("keyset"))
    except RuntimeError as e:
        return {"county": county, "ok": False, "error": str(e)}

    if not _complete(rows, exp):
        return {"county": county, "ok": False, "downloaded": len(rows), "expected": exp,
                "error": "incomplete — cache NOT replaced"}

    # OPTIONAL SITUS OVERLAY (see build_address_overlay). Held to the same completeness
    # gate as the primary layer: a short overlay would silently REGRESS a cache that had
    # addresses last week, so an incomplete one leaves the existing cache in place.
    overlay: dict[str, tuple] = {}
    ocfg = cfg.get("address_overlay")
    if ocfg:
        o_fields = _src_fields(ocfg["id_fields"], {"address": ocfg["address"],
                                                   "unit": ocfg.get("unit")})
        try:
            o_rows, o_exp = await _download_rows(ocfg["url"], ocfg.get("where", "1=1"), o_fields,
                                                 delay_s=delay)
        except RuntimeError as e:
            return {"county": county, "ok": False, "error": f"address overlay {e}"}
        if not _complete(o_rows, o_exp):
            return {"county": county, "ok": False, "downloaded": len(rows), "expected": exp,
                    "overlay_downloaded": len(o_rows), "overlay_expected": o_exp,
                    "error": "address overlay incomplete, cache NOT replaced"}
        overlay = build_address_overlay(o_rows, ocfg)
        del o_rows

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _db_path(county, cfg.get("state")).with_suffix(".tmp")
    if tmp.exists():
        tmp.unlink()
    con = sqlite3.connect(tmp)
    con.execute(PARCELS_DDL)
    con.execute(f"PRAGMA user_version={CACHE_MARKET_VERSION}")
    m = cfg["map"]
    recs = []
    addr_i = _COLS.index("address")
    overlay_filled = 0
    nc_fips = _uses_onemap(cfg)
    for r in rows:
        # key -> the first id_field whose _id_variants produced it, so a later ambiguity
        # check can report which source field each colliding id actually came from
        # (otherwise unrecoverable without re-deriving it from this build code, same
        # auditability gap _build_result's matched_field fix closed for owner_mailing).
        key_field: dict[str, str] = {}
        for f in cfg["id_fields"]:
            if is_placeholder_id(r.get(f), nc_fips=nc_fips):
                continue            # the parcel stays findable under its real ids
            for k in _id_variants(r.get(f)):
                key_field.setdefault(k, f)
        keys = set(key_field)
        if not keys:
            continue
        vals = [_map_val(r, c, m.get(c)) for c in _COLS]
        if overlay and not vals[addr_i]:
            oa = overlay_address(keys, overlay)
            if oa:
                vals[addr_i] = oa
                overlay_filled += 1
        vals = tuple(vals)
        recs.extend((k, *vals, key_field[k]) for k in keys)   # index the parcel under each id variant
    junk = junk_id_cache_reason(recs, nc_fips=nc_fips) or (None if recs else "no usable parcel id")
    if junk:
        con.close()
        tmp.unlink()
        return {"county": county, "ok": False, "downloaded": len(rows), "expected": exp,
                "error": f"junk parcel ids ({junk}), cache NOT replaced"}
    con.executemany("INSERT INTO parcels VALUES(" + ",".join("?" * (2 + len(_COLS))) + ")", recs)
    con.execute("CREATE INDEX idx_id ON parcels(id)")
    con.commit(); con.close()
    final = _db_path(county, cfg.get("state"))
    lost = lost_market_values(final, tmp) if "market_value" in m else None
    if lost:
        tmp.unlink()
        return {"county": county, "ok": False, "downloaded": len(rows), "expected": exp,
                "error": f"{lost}, cache NOT replaced"}
    if county.lower() in _MARKET_MAPPED and final.exists():
        shutil.copy2(final, final.with_name(f"{final.name}.bak"))
    tmp.replace(final)                                # atomic overwrite-in-place
    status = {"county": county, "ok": True, "downloaded": len(rows), "expected": exp,
              "seconds": round(time.time() - t0, 1),
              "mb": round(_db_path(county, cfg.get("state")).stat().st_size / 1e6, 1)}
    if ocfg:
        status["overlay_addresses"] = overlay_filled
    return status


def lost_market_values(old: Path, new: Path) -> str | None:
    """Why `new` must not replace `old`: it lost most of the market values (a renamed field
    reads as blank on every row). None when it is fine to replace."""
    def count(p: Path) -> int:
        try:
            con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            try:
                return con.execute("SELECT count(*) FROM parcels WHERE market_value>0").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error:
            return 0
    had = count(old) if old.exists() else 0
    has = count(new)
    return f"market values fell from {had} to {has}" if has < had / 2 else None


_CONN: dict[str, sqlite3.Connection] = {}


def lookup(county: str, parcel_id: str, state: str | None = None) -> Optional[dict]:
    """Local join: return {owner,address,market_value,tax_value,acreage,living_sqft} or None.

    `state` is REQUIRED for the county names in DUAL_STATE_COUNTIES. Without it
    this returns None rather than guessing which state's parcel layer to read.
    """
    return lookup_with_tier(county, parcel_id, state)[0]


_ZERO_PREFIX_TMS = re.compile(r"\s*(\d{1,4})[-.\s](\d{2})[-.\s](\d{3})\s*")


def _zero_prefix_candidates(v) -> list[tuple[str, str]]:
    """Florence SC: the delinquent list prints the TMS without its leading zeros ("47-03-060") but
    the county layer holds the 5-2-3 form ("00047-03-060", cached undashed). Left-pad the first
    segment. Scoped to Florence in lookup_with_tier because another county's numbering could put an
    unrelated parcel at the padded id (parcel_from_address doc, section 8a)."""
    m = _ZERO_PREFIX_TMS.fullmatch(str(v or ""))
    return [(f"{int(m.group(1)):05d}{m.group(2)}{m.group(3)}", "zero_prefix")] if m else []


#: Columns this module will not hand out from a cache snapshot older than
#: CACHE_VALUE_MAX_AGE_DAYS — see that constant's comment for why value fields
#: specifically need a freshness bound and owner/address/sqft/acreage don't.
_STALE_DROPPED_COLS = ("market_value", "tax_value", "land_value", "bldg_value")

#: County assessor/auditor roll files obtained by public-records request
#: (scripts/ingest_county_roll.py) live in a SIDECAR file beside the layer cache,
#: <stem>.roll.sqlite, so the weekly layer refresh (which rebuilds <stem>.sqlite from
#: the county layer) can never wipe them. lookup_with_tier reads the layer cache first
#: and lets the roll fill only what the layer lacks; a county with no layer at all is
#: served by its roll alone. Rows carry prov ('county_roll_request') and prov_date (the
#: roll file's own date).
ROLL_PROVENANCE = "county_roll_request"
ROLL_PROV_COLS = ("prov", "prov_date")
#: A roll is an annual official file; its VALUE columns are handed out for this long after
#: its prov_date (one assessment year plus slack), owner/mailing/facts without a limit.
ROLL_VALUE_MAX_AGE_DAYS = 400.0


def roll_db_path(county: str, state: str | None = None) -> Path:
    """The roll sidecar for a county: data/parcel_cache/<stem>.roll.sqlite."""
    p = _db_path(county, state)
    return p.with_name(p.name[: -len(".sqlite")] + ".roll.sqlite")


def ensure_columns(con: sqlite3.Connection, extra: tuple[str, ...] = ()) -> list[str]:
    """Schema migration in place: add any _COLS (and `extra`) column a `parcels` table lacks.
    Existing rows read NULL in the new columns. Returns the columns added."""
    have = {r[1] for r in con.execute("PRAGMA table_info(parcels)")}
    added = []
    for c in list(_COLS) + list(extra):
        if c not in have:
            con.execute(f"ALTER TABLE parcels ADD COLUMN {c} {_COL_TYPES.get(c, 'TEXT')}")
            added.append(c)
    return added


_CONN_COLS: dict = {}


def _conn_and_cols(p: Path) -> tuple[sqlite3.Connection, tuple[str, ...]]:
    """A cached read-only connection plus the schema columns this FILE actually has, so a
    cache written before a column existed stays readable (migration on read)."""
    ckey = p.name     # same key enrichment_prior_correction pre-opens connections under
    con = _CONN.get(ckey)
    cols = _CONN_COLS.get(ckey)
    if con is None:
        con = _CONN[ckey] = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        cols = None   # a new connection (or a different file under the same name): re-read
    if cols is None or _CONN_COLS.get("__con__" + ckey) is not con:
        try:
            have = {r[1] for r in con.execute("PRAGMA table_info(parcels)")}
        except sqlite3.DatabaseError:
            have = set()
        cols = _CONN_COLS[ckey] = tuple(
            c for c in list(_COLS) + list(ROLL_PROV_COLS) + ["id_field"] if c in have)
        _CONN_COLS["__con__" + ckey] = con     # the connection these columns were read from
    return con, cols


def _row_to_dict(row: tuple, *, drop_value: bool, cols: tuple[str, ...] = _COLS) -> dict:
    if drop_value:
        return {c: v for c, v in zip(cols, row)
                if v not in (None, "") and c not in _STALE_DROPPED_COLS}
    return {c: v for c, v in zip(cols, row) if v not in (None, "")}


def _query_file(p: Path, county: str, parcel_id: str,
                drop_value: bool) -> tuple[Optional[dict], Optional[str]]:
    con, cols = _conn_and_cols(p)
    if not cols:
        return None, None
    sel = "SELECT " + ",".join(cols) + " FROM parcels WHERE id=?"
    pad_rows: list[dict] = []
    cands = _lookup_candidates(parcel_id)
    if str(county).strip().lower() == "florence":
        cands = cands + _zero_prefix_candidates(parcel_id)
    for k, tier in cands:
        try:
            rows = con.execute(sel, (k,)).fetchall()
        except sqlite3.OperationalError:
            return None, None   # unreadable / foreign schema: the weekly refresh rebuilds it
        if not rows:
            continue
        dicts = [_row_to_dict(row, drop_value=drop_value, cols=cols) for row in rows]
        if tier == "zero_pad":
            pad_rows.extend(dicts)     # never take the first: prove there is only one parcel
            continue
        if len(dicts) > 1:
            # Same safety rule zero_pad already had, now applied to the exact/zero_suffix
            # tiers too: a Mitchell County live check (2026-12-23) found one id (its own
            # TaxAcct field) genuinely shared by two different physical parcels -- the old
            # fetchone() here would have silently returned whichever one SQLite scanned
            # first. Require every candidate row under this id to agree on owner, situs
            # AND mailing before trusting any of them.
            ident = {(d.get("owner"), d.get("address"), d.get("owner_mailing")) for d in dicts}
            if len(ident) > 1:
                return None, "ambiguous"   # a real miss, tagged so a caller can log/count it
        return dicts[0], tier
    if pad_rows:
        ident = {(d.get("owner"), d.get("address"), d.get("owner_mailing")) for d in pad_rows}
        if len(ident) == 1:
            return pad_rows[0], "zero_pad"
    return None, None


def _roll_value_stale(prov_date) -> bool:
    try:
        d = datetime.fromisoformat(str(prov_date)[:10]).replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    return (datetime.now(timezone.utc) - d).days > ROLL_VALUE_MAX_AGE_DAYS


#: SC counties whose only value column is the assessed figure (4% or 6% of the taxable value,
#: about $100 on 39 acres of farm land). Caches built before 2026-12-30 still hold it as
#: market_value/tax_value, so it is dropped on the way out too.
ASSESSED_ONLY_COUNTIES = frozenset({"barnwell", "saluda", "jasper"})
#: of those, the ones whose layer also publishes the market figure: a cache built with it carries
#: CACHE_MARKET_VERSION and its values are read
_MARKET_MAPPED = frozenset({"barnwell", "saluda"})
CACHE_MARKET_VERSION = 1


#: assessed is 4% or 6% of market; a cache whose median value is under this share of the
#: recorded sale price holds assessed figures
_ASSESSED_SALE_SHARE = 0.15
_SHARE_SEEN: dict[tuple, bool] = {}


def _small_share_of_sales(path) -> bool:
    """True unless the cache's own sales show its values are market figures."""
    where = " FROM parcels WHERE market_value>0 AND sale_price+0>10000"
    try:
        key = (str(path), Path(path).stat().st_mtime_ns)
        if key not in _SHARE_SEEN:
            con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                n = con.execute("SELECT count(*)" + where).fetchone()[0]
                mid = con.execute("SELECT market_value/(sale_price+0)" + where + " ORDER BY 1 LIMIT 1 OFFSET ?",
                                  (n // 2,)).fetchone()
            finally:
                con.close()
            _SHARE_SEEN[key] = mid is None or mid[0] < _ASSESSED_SALE_SHARE
        return _SHARE_SEEN[key]
    except (OSError, sqlite3.Error):
        return True


def holds_assessed_value(county: str | None, path) -> bool:
    """The cache file's market_value/tax_value is an assessed figure and must not be read."""
    c = str(county or "").strip().lower()
    if c not in ASSESSED_ONLY_COUNTIES:
        return False
    if c not in _MARKET_MAPPED:
        return _small_share_of_sales(path)
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return con.execute("PRAGMA user_version").fetchone()[0] < CACHE_MARKET_VERSION
        finally:
            con.close()
    except sqlite3.Error:
        return True


def _repaired(hit: Optional[dict], county: str, state: str | None) -> Optional[dict]:
    """The hit with a damaged owner mailing rebuilt, or left out when it cannot be."""
    if not hit or not hit.get("owner_mailing"):
        return hit
    fixed = mailing_repair.repair(hit["owner_mailing"], county, state or "NC")
    if fixed == hit["owner_mailing"]:
        return hit
    out = {k: v for k, v in hit.items() if k != "owner_mailing"}
    if fixed:
        out["owner_mailing"] = fixed
    return out


def lookup_with_tier(county: str, parcel_id: str,
                     state: str | None = None) -> tuple[Optional[dict], Optional[str]]:
    """lookup() plus WHICH id form matched: 'exact' (the forms this module has always
    tried), 'zero_suffix' or 'zero_pad' (see _lookup_candidates), or None on a miss.
    Scripts use the tier to report how many hits the tolerance added.

    PROVEN STALE 2026-10-02 (see CACHE_VALUE_MAX_AGE_DAYS): market_value/tax_value
    are omitted from the returned dict when this county's cache is older than that
    bound, so a caller filling from this result never silently publishes a dollar
    figure the next weekly refresh would have corrected — it falls through to its
    own live-query path instead, the same as a cache MISS already does. Every
    current caller already treats these keys as optional (`pc.get("market_value")`),
    so an absent key is a safe, backward-compatible no-op for them.

    2026-10-07: columns are read per file (a cache built before year_built/bedrooms/
    bathrooms/stories existed still answers), and a county roll sidecar (roll_db_path)
    fills whatever the layer row lacks, or answers alone when there is no layer cache.
    A field taken from the roll is named in the result's "roll_fields" list, with
    "roll_prov"/"roll_date" beside it.
    """
    try:
        p = _db_path(county, state)
    except ValueError:
        return None, None   # dual-state name, caller had no state — refuse to guess
    if not str(parcel_id or "").strip() or is_placeholder_id(
            parcel_id, nc_fips=_uses_onemap(resolve_layer_cfg(county, state))):
        return None, None   # the caches built before the guard still hold junk ids
    r = roll_db_path(county, state)
    main_hit, tier = (None, None)
    if p.exists():
        main_hit, tier = _query_file(p, county, parcel_id, cache_is_stale(county, state))
    if main_hit and holds_assessed_value(county, p):
        main_hit = {k: v for k, v in main_hit.items() if k not in ("market_value", "tax_value")}
    roll_hit, roll_tier = (None, None)
    if r.exists():
        roll_hit, roll_tier = _query_file(r, county, parcel_id, False)
    if roll_hit:
        prov = roll_hit.pop("prov", None) or ROLL_PROVENANCE
        pdate = roll_hit.pop("prov_date", None)
        if _roll_value_stale(pdate):
            for c in _STALE_DROPPED_COLS:
                roll_hit.pop(c, None)
        base = dict(main_hit or {})
        filled = [k for k, v in roll_hit.items() if k not in base and v not in (None, "")]
        for k in filled:
            base[k] = roll_hit[k]
        if filled:
            base["roll_fields"] = filled
            base["roll_prov"] = prov
            base["roll_date"] = pdate
        return _repaired(base or None, county, state), (tier or (f"roll_{roll_tier}" if roll_tier else None))
    return _repaired(main_hit, county, state), tier
