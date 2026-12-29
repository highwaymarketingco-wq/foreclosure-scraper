"""County GIS enrichment via ArcGIS REST FeatureServer / MapServer endpoints.

Audit confirmed:
  * 9 of 11 SC counties → single shared SCDOT MapServer with one layer per county
  * 12 of 14 NC counties → direct county ArcGIS REST endpoints (same query syntax)
  * Abbeville SC + Yancey NC → JS-only / qPublic; covered by enrichment_apify.py

For each listing with an address + county + state we:
  1. Look up the right FeatureServer URL + address-search field for that county
  2. Query ?where=<addr_field> LIKE '%<street>%' and pull JSON attributes
  3. Map county-specific field names to our Listing schema
  4. Fill missing fields without overwriting good data we already have
"""
from __future__ import annotations

import asyncio
import re
import ssl
from functools import lru_cache
from typing import Any

import certifi
import httpx
import structlog

from .http_client import client
from .situs_match import exact_house_street
from .models import Listing, ListingType, PropertyKind
from . import owner_freshness
from .sensitive_fields import drop_sensitive

log = structlog.get_logger()


# Montgomery NC's www.webgis.net (Hurt & Proffitt-hosted) sends only its leaf TLS
# cert, missing the "Network Solutions RSA OV SSL CA 4" intermediate -- a server
# misconfiguration, confirmed via `openssl s_client -showcerts`, same class of issue
# enrichment_incarceration.py's _ssl_context() already works around for SC DOC.
# Downloaded from the leaf's own AIA "CA Issuers" URI
# (http://crt.sectigo.com/NetworkSolutionsRSAOVSSLCA4.crt). Adding this one extra
# trusted intermediate never weakens verification for any other host -- it only
# completes the one chain webgis.net fails to serve in full.
_NETSOL_RSA_OV_SSL_CA_4 = """-----BEGIN CERTIFICATE-----
MIIGNTCCBB2gAwIBAgIRAP2bOeDs90bNFDEoYMiujnUwDQYJKoZIhvcNAQEMBQAw
XzELMAkGA1UEBhMCR0IxGDAWBgNVBAoTD1NlY3RpZ28gTGltaXRlZDE2MDQGA1UE
AxMtU2VjdGlnbyBQdWJsaWMgU2VydmVyIEF1dGhlbnRpY2F0aW9uIFJvb3QgUjQ2
MB4XDTI1MDgyMDAwMDAwMFoXDTM1MDgxOTIzNTk1OVowWjELMAkGA1UEBhMCVVMx
HzAdBgNVBAoTFk5ldHdvcmsgU29sdXRpb25zLCBMTEMxKjAoBgNVBAMTIU5ldHdv
cmsgU29sdXRpb25zIFJTQSBPViBTU0wgQ0EgNDCCAaIwDQYJKoZIhvcNAQEBBQAD
ggGPADCCAYoCggGBANF22vxZGfteJOGzGeFU7IUE9kMXa1Um5fhaXl87kSU4Cujw
mmQSfGhh5ZkyMqjDQuUriIBdxWHsx1b6gngZWMscIWSMi5QU7h87m8uA3GhmBb3q
sjG2a4jndn1fv8DTUCmpIM5B6GQADdhMvn9UB9qyoRQAL4eEcQD7VX+XOnMe/RGK
Fqhgts+2SJDx+uPSc9rQK1egoIETX3aluX3YPHpNoeENymFzCR/bq5DhrXPBiir1
xX0aDSN7ZLgo1YZGX8ORIRnhYhD5uoRqSsKIVfyE8ov4J3D+B9jslKmmMqtpunRU
nWocYqXTzcrEsZtPZnWrfthzDhcea8h7iy1WHZU7qmYrmcDylMEl8PpogsbBLit3
CEpStZnQktlDYmFSXG2+6W5GcSX6O6fwTtESO3BHwervpUYz1D3xWM6v/g2U2YSw
wAxS3Wdx/Ibv3hvNGTCXFm/+MZtbsRqq8e8SD9aDF6+61GPnYaOGorLkIbEk/eg+
goeiQ+BKvMFZhtJJGwIDAQABo4IBbzCCAWswHwYDVR0jBBgwFoAUVnNYZJX5khqw
EioEYnmhQBWIIUkwHQYDVR0OBBYEFGkt2MRqitg4HehS62tTyKERZlTvMA4GA1Ud
DwEB/wQEAwIBhjASBgNVHRMBAf8ECDAGAQH/AgEAMBMGA1UdJQQMMAoGCCsGAQUF
BwMBMBMGA1UdIAQMMAowCAYGZ4EMAQICMFQGA1UdHwRNMEswSaBHoEWGQ2h0dHA6
Ly9jcmwuc2VjdGlnby5jb20vU2VjdGlnb1B1YmxpY1NlcnZlckF1dGhlbnRpY2F0
aW9uUm9vdFI0Ni5jcmwwgYQGCCsGAQUFBwEBBHgwdjBPBggrBgEFBQcwAoZDaHR0
cDovL2NydC5zZWN0aWdvLmNvbS9TZWN0aWdvUHVibGljU2VydmVyQXV0aGVudGlj
YXRpb25Sb290UjQ2LnA3YzAjBggrBgEFBQcwAYYXaHR0cDovL29jc3Auc2VjdGln
by5jb20wDQYJKoZIhvcNAQEMBQADggIBAIiLsCWqfi/pSvkMYzmXjwFKkkg8mcym
YA4OxNYxrZGiUmG6YHBuviSbsPLIsYjsonz1Tpn5JKRFkufx1l9Xt7R0ZJHMpgLp
QQ9uOkg9F3+it1GrbXBoMjng+craIl1wHz+hOgkI/y4Xjp6F8QhsZ7PqOI6+v74f
vKY4aV1lE/zJBxKr1iTwRL1c8BiK0IBJVvQbSC3c3VcLk6Xnr1T0v3/G8EmWt2Pp
MVMzScMo+uQXcgz5umpfI2PRfOUXI+N1K9vIU3XTrkXEsMmg7Ancpe21WLwD727a
LOLp/w+FxsemyBtvZgfAKTLUcsNVg3nL6RXBHxCbuztQ892w2la/2fC2XgcS2k0c
pqCuHcGbN14DyDQ2oyktDMtuShCxNXEWjHshkIZgsZw1w6DN9LkJ/IPK0Ea5B0fT
XMGkQM1wCUWSDODauCiIfkzk3OGKbi//HsZZWTOlph06JPbmRgIUIyW/7QrbdatJ
CoIFYczrgEAv+5ARt8ziqLrprHMTASVPfvXCpNVPxpJDAw8kRUam0oCPCu4fnSNC
xG3CZiHdU+x8xAcQdeA0lTnEs5AYglRkefRmq/NJnRv5vn6iPNjykNdMsecFdCqi
ys1IkQGmjmTONP90HnJnTnhpSsjcJ9+R1gUPoNcA5UWv7QkvvXMGmEoPd6B0U2Vi
cmDP42Smg0yZ
-----END CERTIFICATE-----
"""


@lru_cache(maxsize=1)
def _montgomery_ssl_context() -> ssl.SSLContext:
    """Default certifi trust store PLUS the NetSol intermediate above. Built once
    per process, not once per lookup (see enrichment_incarceration._ssl_context)."""
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cadata=_NETSOL_RSA_OV_SSL_CA_4)
    return ctx


_MONTGOMERY_HOST = "www.webgis.net"


def _client_for(base_url: str, default: httpx.AsyncClient,
                 cert_client: httpx.AsyncClient | None) -> httpx.AsyncClient:
    """`cert_client` for a host needing the extra trusted intermediate above, else
    `default` (the normal shared client)."""
    if cert_client is not None and _host_of(base_url) == _MONTGOMERY_HOST:
        return cert_client
    return default


# ---- SC: single SCDOT base URL with per-county layer ID ---------------------------

SCDOT_BASE = "https://smpesri.scdot.org/arcgis/rest/services/GISMapping/SC_Parcels/MapServer"

# ---- Generic per-host ArcGIS circuit-breaker --------------------------------
# Generalized from the SCDOT token-wall (2026-08-12: HTTP 200 +
# {"error":{"code":499,"Token Required"}}). ANY ArcGIS host that goes token-walled
# OR starts timing out will otherwise be re-hit per-lead across
# parcel_from_geo / gis_attrs / cama / recorded_comps / owner_mailing / footprint
# with no cross-lead memory — the class that dragged a run to 16h on 2026-08-13.
# The breaker trips a host on the FIRST token/auth error OR after N consecutive
# hard failures (timeout/connection), and every later call to that host
# short-circuits for the life of the process. Hosts stay WIRED — a fresh process
# (or a lifted wall / provided token) resolves against them normally again.
from urllib.parse import urlparse as _urlparse

_WALLED_HOSTS: set[str] = set()
_HOST_FAILS: dict[str, int] = {}
_HOST_FAIL_TRIP = 8  # consecutive hard failures before a host is presumed dead


def _host_of(url: str) -> str:
    try:
        return (_urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def host_walled(url: str) -> bool:
    """True once the host behind ``url`` has been tripped this process."""
    return _host_of(url) in _WALLED_HOSTS


def mark_host_walled(url: str, reason: str = "") -> None:
    """Trip the breaker for a host (idempotent; logs once)."""
    h = _host_of(url)
    if h and h not in _WALLED_HOSTS:
        _WALLED_HOSTS.add(h)
        log.warning("arcgis.host_walled", host=h,
                    reason=reason or "arcgis error / repeated timeout",
                    note="skipping this host for the rest of this run")


def note_host_ok(url: str) -> None:
    """A clean response — reset the host's consecutive-failure counter."""
    h = _host_of(url)
    if h:
        _HOST_FAILS[h] = 0


def note_host_hard_failure(url: str) -> None:
    """A timeout/connection error (NOT a normal empty result). Trip after N in a row."""
    h = _host_of(url)
    if not h:
        return
    _HOST_FAILS[h] = _HOST_FAILS.get(h, 0) + 1
    if _HOST_FAILS[h] >= _HOST_FAIL_TRIP:
        mark_host_walled(url, reason=f"{_HOST_FAILS[h]} consecutive hard failures")


def is_arcgis_error(data: Any) -> bool:
    """ArcGIS reports failure as HTTP 200 + an ``error`` object, so status alone lies."""
    return isinstance(data, dict) and isinstance(data.get("error"), dict)


def is_token_error(data: Any) -> bool:
    """Auth/token wall: code 499/498/403 or a 'token'/'not authorized' message."""
    if not is_arcgis_error(data):
        return False
    err = data["error"]
    msg = str(err.get("message", "")).lower()
    return err.get("code") in (499, 498, 403) or "token" in msg or "not authorized" in msg


# --- backward-compat SCDOT aliases (existing wiring + tests use these) --------
def scdot_walled() -> bool:
    return host_walled(SCDOT_BASE)


def mark_scdot_walled() -> None:
    mark_host_walled(SCDOT_BASE, reason="SC_Parcels 200+Token Required")


def is_scdot_token_error(data: Any) -> bool:
    return is_token_error(data)


# Per-county situs-field overrides for SC SCDOT layers whose address column
# can't be auto-detected by _detect_addr_field (verified live 2026-06-26).
# The auto-detector looks for ADDR/STREET/SITUS-style names; these layers either
# split situs across number+name columns (no single match) or only expose an
# owner-mailing field that the detector would otherwise pick. We pin the field
# the LIKE should match against so the SALEP/SALEDT/value aliases can actually
# fire. Counties whose situs auto-detects cleanly (Pickens=LOCADD,
# Anderson=PHYS_ADDR, Beaufort=SitusAddre) are intentionally absent.
SC_SITUS: dict[str, str] = {
    "Charleston": "PROP_ST_NA",   # split: PROP_ST_NO + PROP_ST_NA; match the name
    "Georgetown": "StreetName",   # split: StreetNumber + StreetName; match the name
    "Laurens": "Property_A",      # full situs; auto-detect wrongly picks owner-mail Address1
}

SC_LAYER: dict[str, int] = {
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

# Sentinel addr_field for layers with NO single situs column — the address is
# split across component fields. When a county's addr_field starts with
# "__concat:", _arcgis_query LIKE-matches the street-name component and
# _stitch_situs() rebuilds the full situs on read.
_BRUNSWICK_CONCAT = "__concat:HouseNumber+StreetDirection+StreetName+StreetType__"
# Georgetown SC splits situs across StreetNumber + StreetName (2026-08-12).
_GEORGETOWN_CONCAT = "__concat:StreetNumber+StreetName__"


# SCDOT SC_Parcels went TOKEN-WALLED 2026-08-12 (HTTP 200 + body
# {"error":{"code":499,"message":"Token Required"}} on the service root AND every
# layer query), which silently killed owner/situs resolution for every SC county.
# SC_GIS is the county-native replacement: same {url, addr_field} shape as NC_GIS.
# addr_field=None -> situs auto-detects via FIELD_ALIASES; a pinned string -> the
# situs column to LIKE-match (for layers whose field name isn't in the aliases).
# Endpoints probed live 2026-08-12 (docs/sc_gis_endpoints_*.md). Counties with no
# free county-native owner+situs path are in docs/walls_register.md. One entry
# (Anderson, added 2026-09-30) is situs+value only, not owner+situs — see its
# inline comment below; owner is confirmed masked server-side there.
SC_GIS: dict[str, dict[str, Any]] = {
    "Spartanburg": {
        "url": "https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0/query",
        "addr_field": None,   # situs PropertyLocation, owner OwnerName (both aliased)
    },
    "Laurens": {
        "url": "https://laurenscountygis.org/arcgis/rest/services/Pebble/TaxParcel/MapServer/5/query",
        "addr_field": None,   # situs Property_Address (aliased), owner Owner/Name1
    },
    "Pickens": {
        "url": "https://services1.arcgis.com/59960rq18IxUcAVI/arcgis/rest/services/Pickens_Open_data/FeatureServer/6/query",
        "addr_field": None,   # situs LOCADD (added to aliases), owner NAME1 (aliased)
    },
    "Colleton": {
        "url": "https://services1.arcgis.com/m0cnLGKdhwao8WvM/arcgis/rest/services/Public_Data/FeatureServer/2/query",
        "addr_field": None,   # situs PropertyAddress (aliased), owner OwnerName1 (added)
    },
    "Beaufort": {
        # Every column is GisFile_-prefixed so situs won't auto-detect; pin it.
        # owner GisFile_Owner1 + value GisFile_Appraised + deed GisFile_Book/Page
        # are added to the alias tables below.
        "url": "https://gis.beaufortcountysc.gov/server/rest/services/EnerGov/MapServer/1/query",
        "addr_field": "GisFile_SitusAddre",
    },
    "Georgetown": {
        # Situs is split across StreetNumber + StreetName; match on the name and
        # stitch the full situs on read (owner Owner1 is already aliased).
        "url": "https://gis1.georgetowncountysc.org/portal/rest/services/GCGIS_Energov/MapServer/2/query",
        "addr_field": _GEORGETOWN_CONCAT,
    },
    "Charleston": {
        # Parcel layer (61): owner OWNER1 + PID, NO situs. address_owner_v2 joins
        # the sibling Address-Points layer (1) by PID for the situs (SC_SITUS_JOIN
        # below). addr_field=None here: enrich's address path no-ops for Charleston
        # (61 has no situs), while the name->address resolver does the PID join.
        "url": "https://gisccapps.charlestoncounty.org/arcgis/rest/services/GIS_VIEWER/New_Parcel_Search/MapServer/61/query",
        "addr_field": None,
    },
    "Anderson": {
        # SITUS + VALUE ONLY — owner is a confirmed genuine dead end here (see
        # below), unlike every other SC_GIS entry which resolves both.
        # Re-verified live 2026-09-30 (this session). Two public Anderson
        # ArcGIS hosts publish the SAME schema (both are mirrors of the same
        # county CAMA extract, "LocalGovernment.DBO.Parcels_County"):
        #   gis.cityofandersonsc.com/.../WaterUtilities/County_Parcels/FeatureServer/0
        #   propertyviewer.andersoncountysc.org/.../NewPropertyViewer/MapServer/5
        # Fields on both: TMS, TAX_DIST, DBOOK, DPAGE, PHYS_ADDR, SALE_PRICE,
        # MRKT_VALUE, SALE_YEAR, TAXOWNSTR, CPLAT, RATIO, ACPASS_LOOKUP (+
        # JOINFLD/DESCRIPTIO/PARENT/DIMENSIONS). PHYS_ADDR (real situs, e.g.
        # "413 WYATT RD"), MRKT_VALUE, SALE_PRICE/SALE_YEAR and DBOOK/DPAGE are
        # all live, non-null, and LIKE-match correctly (verified: 5/5 "WYATT RD"
        # query hits, plausible values $46,500-$510,570). All already covered
        # by FIELD_ALIASES (PHYS_ADDR/MRKT_VALUE/DBOOK/DPAGE/SALE_YEAR/
        # SALE_PRICE) so no new aliases were needed.
        #   OWNER IS GENUINELY MASKED, confirmed independently on BOTH hosts
        # today: TAXOWNSTR is the only owner-shaped column and is always-null
        # (10/10 and 8/8 live samples respectively) — this is server-side
        # redaction, not a naming mismatch. TAXOWNSTR is deliberately NOT added
        # to FIELD_ALIASES's owner_name list (it would only ever resolve to
        # empty here and the alias would risk false-matching another county's
        # real owner-ish field later). Real Anderson owner names come only from
        # the offline sc_parcel_mailing bulk roll
        # (enrichment_owner_mailing.SC_OFFLINE_OWNER_ROLL) — unaffected by this
        # change.
        #   NOTE: enrichment_owner_mailing.COUNTY_GIS["SC:Anderson"] still
        # queries OWNER/OWNER_ADDR/CITY/ZIPCODE/PREV_OWNER — those columns no
        # longer exist on the live schema (schema drift since the 2026-08-03
        # comment there). ArcGIS silently drops unknown outFields instead of
        # erroring, so that lookup now always returns owner="" AND mailing="",
        # which trips _build_result's "if not owner and not mailing: return
        # None" gate — the situs/value/deed it DOES match gets silently
        # discarded every time. Flagged separately for cleanup; not touched
        # here (out of this session's scope, and not needed for this SC_GIS
        # fix — this resolver is independent of that one).
        "url": "https://gis.cityofandersonsc.com/arcgis/rest/services/WaterUtilities/County_Parcels/FeatureServer/0/query",
        "addr_field": "PHYS_ADDR",
    },
    "Hampton": {
        # services8.arcgis.com, county's own ArcGIS Online org (hamptoncountyscgis),
        # Parcels_Published_view/FeatureServer/1 — live-verified 2026-12-02, 14,871
        # parcels. Situs is split E911-style (no single column); stitch on read.
        # Parcel id: Parcel_polygons_TMS (100% populated) and Map_Number (99.5%)
        # carry the IDENTICAL value on every sampled row — both added to
        # FIELD_ALIASES["parcel_id"] below, TMS first for the fuller coverage.
        # Owner Name1/Name2 (Name1 already aliased). Value: Tot_Market_Appr is the
        # real appraised figure — Tot_Assesd_Value is SC's 4%/6% owner-occupancy
        # RATIO of that same figure (confirmed live: $90,500 appr -> $3,620 assessed
        # = 4.00% for an owner-occupied parcel; $39,500 -> $2,370 = 6.00% for an LLC
        # rental), the same trap already flagged for Aiken/Oconee — do NOT alias
        # Tot_Assesd_Value as tax_value, it would understate every value ~16-25x.
        "url": "https://services8.arcgis.com/6eabNhFouHU5vuYk/arcgis/rest/services/Parcels_Published_view/FeatureServer/1/query",
        "addr_field": "__concat:Street_Number_E911+Street_Name_E911__",
    },
    # WALLED (no free county-native owner+situs) — see docs/walls_register.md:
    #   Cherokee, Union (WAF-403), Oconee (owner has no situs; situs points
    #   exist on unlinked E911 layers with no parcel key to join on).
}


# ---- NC: direct ArcGIS REST per county ------------------------------------------

NC_GIS: dict[str, dict[str, Any]] = {
    # Audited 2026-06-15 against live FeatureServer schemas. Each addr_field
    # was verified against a real parcel from docs/listings.json. Tests in
    # tests/test_nc_gis_addr_fields.py guard against future drift.
    #
    # When a county's FeatureServer exposes only parcel geometry with no
    # situs/property-address field, set addr_field=None — the resolver
    # skips writing a street address (parcel_id + centroid still useful).
    "Mecklenburg": {
        "url": "https://meckgis.mecklenburgcountync.gov/server/rest/services/TaxParcel_Camaownershipvalues/FeatureServer/0/query",
        "addr_field": "situsaddress1",
    },
    "Buncombe": {
        "url": "https://gis.buncombecounty.org/arcgis/rest/services/property_bc_dis/MapServer/1/query",
        # NOT `Address`: on this layer Address/CityName/State/Zipcode are the OWNER'S
        # MAILING address (live 2026-10-06, see _LAYER_SCHEMAS), and the old string sent
        # the auto-detector to it, so a lead's street was LIKE-matched against where
        # owners get mail. The situs is split; match HouseNumber + streetname.
        "addr_field": "__concat:HouseNumber+NumberSuffix+direction+streetname+StreetType+PostDirection__",
    },
    "Henderson": {
        "url": "https://gisweb.hendersoncountync.gov/arcgis/rest/services/Parcels/FeatureServer/0/query",
        "addr_field": "LOCATION_ADDR",
    },
    "Rutherford": {
        # MapServer/6 exposes only parcel geometry + MBL/PIN/REID, no address.
        # Real situs lives at the tax-assessor (a separate, JS-rendered site).
        # TODO: find a Rutherford FeatureServer that exposes situs, or pair
        # with countywide centerline geocode by MBL.
        "url": "https://gis.rutherfordcountync.gov/server/rest/services/MapMetricsServiceRutherford/MapServer/6/query",
        "addr_field": None,
    },
    "Cleveland": {
        # WAS Tax/Tax/MapServer/1 (60,245 rows, GIS_PID/GIS_PIN/GIS_Owner* only,
        # NO address field) — so every Cleveland query returned [] and the county
        # sat at 1.2% parcel_id / 1.2% deed on the board. The Basemap service
        # carries the joined COUNTY_* CAMA extract (verified live 2026-08-03:
        # 70,059 rows, situs 99.4%, owner 99.4%, mailing+city+state+zip 99.4%).
        #
        # TRUNCATION: the upstream CAMA extract hard-caps COUNTY_ADDRESS,
        # COUNTY_OWNER_1 and COUNTY_MAILING_ADDRESS at 20 chars (measured over
        # all 70,059 rows: 9,032 / 23,539 / 11,893 rows sit at exactly len 20 and
        # NONE exceed it). Two of the three are repairable from sibling columns on
        # this same layer — see _repair_cleveland(). COUNTY_MAILING_ADDRESS has no
        # untruncated sibling and is the residual wall.
        "url": "https://gis.clevelandcounty.com/arcgis/rest/services/Basemap/Parcels/MapServer/0/query",
        "addr_field": "COUNTY_ADDRESS",
        "out_fields": (
            "GIS_PID,GIS_PIN,GIS_Owner1,GIS_Owner2,GIS_Calculated_Acres,"
            "GIS_Deeded_Acres,COUNTY_PID,COUNTY_ADDRESS,COUNTY_OWNER_1,"
            "COUNTY_OWNER_2,COUNTY_MAILING_ADDRESS,COUNTY_CITY,COUNTY_STATE,"
            "COUNTY_ZIP,COUNTY_LAND_VALUE,COUNTY_BUILDING_VALUE,"
            "COUNTY_TOTAL_VALUE,COUNTY_DEED,COUNTY_PAGE,COUNTY_ACRES,"
            "LOCATE_ADDRESS"
        ),
    },
    "Polk": {
        "url": "https://services1.arcgis.com/23uf7jKvz6SRPFWJ/arcgis/rest/services/TaxParcels/FeatureServer/0/query",
        "addr_field": "PHYSICAL_STREET_ADDRESS",
    },
    "Gaston": {
        # WAS cogserver.gastonianc.gov (the CITY of Gastonia server) MapServer/0:
        # alive but a thinner, staler copy — 115,066 rows and no bed/bath, no
        # vacancy flag, no prior-year owner, no precomputed lat/lng.
        # The COUNTY's own service is the authority (verified live 2026-08-03):
        # 117,565 rows, PHYSSTRADD situs 99.97%, Latitude/Longitude 100%,
        # XBEDRM/XBATHS 73.7%, plus the VacantImpro / CURR_STATE / PRVYRNAME1
        # columns the cohort flags in _cohort_flags() are built from.
        # NOTE the layer id is 11, NOT 0 — /FeatureServer/0 returns HTTP 500;
        # Parcels is the only layer published on this service and it is id 11.
        "url": "https://gis.gastoncountync.gov/publicgis/rest/services/PublicGIS/Parcels/FeatureServer/11/query",
        "addr_field": "PHYSSTRADD",
        "out_fields": (
            "PIN,PID,AKPAR,PHYSSTRADD,CURR_NAME1,CURR_NAME2,CURR_ADDR1,"
            "CURR_ADDR2,CURR_CITY,CURR_STATE,CURR_ZIPCODE,JAN1_NAME1,"
            "PRVYRNAME1,PRVYRNAME2,FMV_LAND,FMV_IMPRV,FMV_TOTAL,TOTVAL,"
            "DEED_BOOK,DEED_PAGE,SALEDATE,SALE_DAY,SALE_MTH,SALE_YEAR,"
            "SALESAMT,YEARBLT,SQFT,XBEDRM,XBATHS,XHBATHS,CALCAC,DEEDAC,"
            "VacantImpro,property_use,STRUCTTYPE,Latitude,Longitude,ZIP"
        ),
    },
    "Transylvania": {
        # This layer has NO situs column. Verified live 2026-08-03 on real rows:
        #   OWNER_NAME = owner 1        ADDRESS_1  = owner 2's NAME (not an address)
        #   ADDRESS_3  = owner MAILING street   CITY/STATE/ZIP_CODE = MAILING city/st/zip
        #   LEGAL_ADDR = a legal description ("LOT 1 Whitewater Cove 2.00")
        # addr_field was "ADDRESS_3", which LIKE-matched the property's street
        # against the OWNER'S MAILING address — a match there means the owner
        # happens to live on a similarly-named street, not that we found the
        # parcel. Set to None: parcel_id + centroid are still useful and a wrong
        # parcel_id corrupts the dedupe key. Mailing/owner for this county is
        # handled properly in enrichment_owner_mailing.COUNTY_GIS["NC:Transylvania"].
        "url": "https://gis.transylvaniacounty.org/server/rest/services/Parcels/MapServer/2/query",
        "addr_field": None,
    },
    "McDowell": {
        "url": "https://services9.arcgis.com/ETP7IuCigkUz7iI9/arcgis/rest/services/McDowell_Parcels/FeatureServer/0/query",
        "addr_field": "siteadd",
    },
    "Lincoln": {
        # 2026-12-15 HOST MIGRATION: arcgisserver.lincolncountync.gov is fully dead (every
        # path 404s, see enrichment_owner_mailing.COUNTY_GIS["NC:Lincoln"]'s own note).
        # Replacement confirmed on the new host's Tax/Server_OperationalSP/MapServer, layer
        # 6 ("Parcels") -- the SAME layer owner_mailing's fix (commit f18aa83b) already
        # verified live, field names unchanged (PHYSICALADDR present). The new host also
        # still has a service literally named Server_TaxParcelViewerSP, but its layer 0 is
        # a DIFFERENT table ("TaxParcelPublishing": plat/deed reference fields, no
        # PHYSICALADDR) -- confirmed by direct field-list comparison, not assumed from the
        # matching name.
        "url": "https://gis.lincolncountync.gov/server/rest/services/Tax/Server_OperationalSP/MapServer/6/query",
        "addr_field": "PHYSICALADDR",
    },
    "Madison": {
        "url": "https://services1.arcgis.com/SIYkiqjmENweC50g/arcgis/rest/services/Parcels_NC/FeatureServer/0/query",
        "addr_field": "ADDR",
    },
    "Mitchell": {
        # LocAddr returns street name only (no house #). MailAddr is owner
        # mailing, often the situs for owner-occupied but not always. The
        # resolver should prefer LocAddr + house-number from any neighbor
        # field if present; leaving LocAddr here so behaviour is unchanged
        # for now and the resolver can keep enriching from there.
        "url": "https://mapping.mitchellcountync.gov/arcgis/rest/services/WebMapNew/MapServer/12/query",
        "addr_field": "LocAddr",
    },
    "Burke": {
        "url": "https://services3.arcgis.com/axQ4OCSpcxALIQsV/arcgis/rest/services/Tax_Parcels/FeatureServer/0/query",
        "addr_field": "LOCATION_ADDR",
    },
    "Montgomery": {
        # www.webgis.net/arcgis/rest/services/NC/Montgomery/MapServer, layer id=1
        # ("Parcels"). Found via the county's own site -> www.webgis.net/nc/
        # Montgomery/ -> scripts/siteSettings.js. Live-verified 2026-11-28 against
        # 3 real board parcel_ids: PinNoDash matches the board's parcel_id format
        # exactly (e.g. board '666208893334' == layer PinNoDash '666208893334',
        # PIN itself is the same value dash-formatted '6662 08 89 3334'). PhyAddress
        # is the real situs ("131 STORMY CT" matched the board's "131 Stormy Ct.").
        # TLS note: this host sends only its leaf cert, missing the "Network
        # Solutions RSA OV SSL CA 4" intermediate -- a server misconfiguration, NOT
        # a reason for verify=False. See _montgomery_ssl_context()/_client_for()
        # above and the client-selection branch in enrich() below, which route only
        # this host's queries through a client trusting that one extra intermediate.
        # Explicit out_fields (not "*") matching the Gaston/Cleveland convention --
        # confirmed live this layer carries no SSN-shaped column, but pin the exact
        # list anyway per this file's own standing safeguard.
        "url": "https://www.webgis.net/arcgis/rest/services/NC/Montgomery/MapServer/1/query",
        "addr_field": "PhyAddress",
        "out_fields": (
            "PIN,PinNoDash,Name_1,Name_2,PhyAddress,DeedBook,DeedPage,DeedYear,"
            "TransDate,SalesAmt,LandASVCur,ImpMajASVC,ImpMisASVC,TotASVCur,"
            "YearBuilt,FinishedAr,Num_Baths,Num_Bedrms,Deed_Acre,ACRES,"
            "ClassCode,ClassCdDes,LandUse_YN"
        ),
    },
    # ---- Coastal NC (added 2026-06-26, all live-verified against the layer's
    #      DescribeFeatureType + a real residential address-LIKE query) -------
    "Carteret": {
        # owner=OWNER, situs=PropertyAddress (full "208 LIVE OAK DR ..."),
        # sqft=HtdSqFt, value via _pick (TaxValue family). Polygon geometry.
        "url": "https://arcgisweb.carteretcountync.gov/arcgis/rest/services/Layers/Parceldata/MapServer/0/query",
        "addr_field": "PropertyAddress",
    },
    "Onslow": {
        # owner=OWNER1, situs=PHYSICALADDRESS, value=TAXMARKETVALUE,
        # sqft=HEATEDSQUAREFEET. Polygon geometry.
        "url": "https://maps.onslowcountync.gov/arcgis/rest/services/GISWebsite/GISWebsiteLayers/MapServer/7/query",
        "addr_field": "PHYSICALADDRESS",
    },
    "Brunswick": {
        # owner=Name1. NO single situs field — situs must be built by
        # concatenating HouseNumber + StreetDirection + StreetName + StreetType.
        # addr_field is left as the synthetic sentinel so _arcgis_query knows to
        # build a multi-field LIKE and stitch the situs on read.
        "url": "https://bcgis.brunswickcountync.gov/arcgis/rest/services/Layers/TaxParcels/MapServer/0/query",
        "addr_field": _BRUNSWICK_CONCAT,
    },
    "Pender": {
        # owner=NAME, situs=PROPERTY_ADDRESS, sqft=HEAT_SQ_FT. Polygon geometry.
        # Slow TLS handshake — needs a longer timeout than the default.
        "url": "https://gis.pendercountync.gov/arcgis/rest/services/Layers/MapServer/4/query",
        "addr_field": "PROPERTY_ADDRESS",
    },
    "New Hanover": {
        # Geometry + PID/PIN only on this layer (no owner/value/situs). Use it
        # for parcel-id + centroid; owner/value continue to resolve via the
        # county OneMap fallback elsewhere in the pipeline.
        "url": "https://gis.nhcgov.com/server/rest/services/Layers/IASTAX/MapServer/0/query",
        "addr_field": None,
    },
    # Dare is NOT ArcGIS — it's a GeoServer WFS. Handled by the WFS branch in
    # one() via NC_WFS below, not through this ArcGIS registry.
    #
    # Yancey: no public FeatureServer with parcel layer found as of 2026-06-15.
    # Yancey GIS is hosted at gis.yanceycountync.gov but exposes only static
    # map tiles. Skip until a queryable endpoint becomes available.
}


# ---- NC: GeoServer WFS counties (NOT ArcGIS REST) -------------------------------
#
# A handful of NC coastal counties publish parcels through an OGC WFS endpoint
# (GeoServer) rather than an ArcGIS FeatureServer. The query syntax differs:
# GetFeature + CQL_FILTER instead of ?where=. We model them separately and route
# to _wfs_query() in the resolver.
#
# Dare verified 2026-06-26: geometry field is "geom", native SRS EPSG:3857.
# Address-LIKE via CQL works and srsName=EPSG:4326 returns a WGS84 centroid for
# map markers. Point-intersect via INTERSECTS(geom, POINT(x y)) in 3857 also
# works (used for reverse-geocode when only lat/lng is known).

NC_WFS: dict[str, dict[str, Any]] = {
    "Dare": {
        "url": "https://gs.darecountync.gov/geoserver/Production/wfs",
        "type_names": "Production:tax_polygons24",
        "geom_field": "geom",
        "native_srid": 3857,
        "addr_field": "propertyaddress",
        # field map → Listing-facing concept; consumed by _apply_attrs via the
        # shared FIELD_ALIASES (own1/aprtot/sfla/yrblt/saleprice all added there).
    },
}


# ---- Field-name normalization ----------------------------------------------------

# Upper-plausibility ceiling for a parsed last-sale amount. Spartanburg's
# SaleAmount field returns uninitialized doubles (denormalized junk) like
# 1065353216 / ~1.2e9 for blank cells; without a cap these ship to the
# dashboard as billion-dollar "sales". No residential/parcel sale is anywhere
# near $50M here, so anything above the ceiling is garbage and is dropped.
# (Mirrors enrichment_gis_derived._MAX_SALE and validation.py's $50M guards.)
_MAX_PLAUSIBLE_SALE = 50_000_000.0

FIELD_ALIASES = {
    # NOTE: DEEDBK was historically in this list but it's the DEED BOOK number,
    # not a parcel identifier. Multiple parcels recorded in the same book all
    # get the same value, which then poisons the dedupe key. Removed.
    "parcel_id": ("PIN", "TMS", "REID", "PARCELNUMBER", "parno", "pinnum",
                  "MAPNUMBER", "pid", "PARID", "pid_long", "PARNO",
                  # Cleveland Basemap: GIS_PID == COUNTY_PID (the tax account no.)
                  "GIS_PID",
                  # SC Hampton (2026-12-02, SC_GIS): Parcel_polygons_TMS and
                  # Map_Number carry the identical value; TMS first (100% vs 99.5%
                  # populated). Map_Number is already an established id_fields
                  # convention elsewhere in parcel_cache.py (Darlington, Barnwell,
                  # Saluda, Hampton itself, Chester).
                  "Parcel_polygons_TMS", "Map_Number"),
    "owner_name": ("OwnerName", "OWNAM1", "Owner1", "PROPERTY_OWNER",
                   "full_owner_name", "owner", "ownname", "NAME1", "OWNER_NAME",
                   "Name1", "Name", "OWNER", "NAMECO",
                   # coastal NC: Onslow=OWNER1, Pender=NAME, Dare(WFS)=own1
                   "OWNER1", "NAME", "own1",
                   # Gaston county layer 11 = CURR_NAME1; Cleveland Basemap =
                   # COUNTY_OWNER_1, but GIS_Owner1 is the SAME name untruncated
                   # so it is listed first (see _repair_cleveland).
                   "GIS_Owner1", "CURR_NAME1", "COUNTY_OWNER_1",
                   # SC county-native (2026-08-12): Colleton=OwnerName1,
                   # Beaufort=GisFile_Owner1 (Spartanburg=OwnerName, Pickens=NAME1,
                   # Laurens=Name1 already covered above).
                   "OwnerName1", "GisFile_Owner1",
                   # Montgomery NC webgis.net: Name_1 (underscore; not matched by
                   # the bare "Name1"/"NAME1" aliases already above)
                   "Name_1"),
    "mailing_addr": ("txt_mailaddr1", "MailAddr", "OWNER_MAIL_1", "mailadd",
                     "Mailing_Address", "OwnerMailingAddress",
                     # Gaston county layer 11 = CURR_ADDR1 (owner mailing, NOT
                     # the situs — PHYSSTRADD is the situs);
                     # Cleveland Basemap = COUNTY_MAILING_ADDRESS.
                     "CURR_ADDR1", "COUNTY_MAILING_ADDRESS",
                     # Coastal SC county-native (2026-10-02, docs/
                     # sc_gis_endpoints_coastal.md): Beaufort=GisFile_MailingAdd,
                     # Georgetown=BillingAddress, Colleton=OwnerAddress1,
                     # Horry(HorryCountyGISApp layer 24)=OwnerStreet. Charleston's
                     # mailing is split across MAIL_ST_NO/MAIL_ST_NAME/MAIL_ST_TYPE
                     # (no single field) — handled by a _stitch_situs fallback in
                     # _apply_attrs, not a plain alias here.
                     "GisFile_MailingAdd", "BillingAddress", "OwnerAddress1",
                     "OwnerStreet"),
    "site_address": ("PropertyLocation", "siteadd", "Property_Address", "LocAddr",
                     "LOCATION_ADDR", "PHYS_ADDR", "PHYADDR",
                     "PHYSICAL_STREET_ADDRESS", "SITUS_ADDR", "ADDRESS_1",
                     "SitusAddre", "SitusAddress", "Situs_Addr", "SITUSADDR",
                     # coastal NC: Carteret=PropertyAddress, Onslow=PHYSICALADDRESS,
                     # Pender=PROPERTY_ADDRESS, Dare(WFS)=propertyaddress
                     "PropertyAddress", "PHYSICALADDRESS", "PROPERTY_ADDRESS",
                     "propertyaddress",
                     # Cleveland Basemap: LOCATE_ADDRESS is the untruncated
                     # situs, COUNTY_ADDRESS the 20-char-capped one.
                     "LOCATE_ADDRESS", "COUNTY_ADDRESS",
                     # SC county-native (2026-08-12): Pickens=LOCADD,
                     # Beaufort=GisFile_SitusAddre (pinned as addr_field but must
                     # also be readable back here).
                     "LOCADD", "GisFile_SitusAddre",
                     # Horry (2026-10-02): HorryCountyGISApp layer 22 ("Addresses")
                     # publishes the full situs as a single ADDRESS field, joined
                     # to the CAMA layer (24) by TMS — see
                     # sc_coastal_rosters._COASTAL_SC_GIS.
                     "ADDRESS",
                     # Montgomery NC webgis.net: PhyAddress (physical situs,
                     # confirmed live -- distinct from the Addr_1-4 mailing block)
                     "PhyAddress"),
    "acreage": ("Acreage", "ACRES", "gisacres", "ACREAGE", "LegalAc",
                "DEEDED_ACRES", "Acres", "ACRE", "Acres_Calc",
                # Gaston county layer 11 = CALCAC/DEEDAC; Cleveland = COUNTY_ACRES
                "CALCAC", "DEEDAC", "COUNTY_ACRES", "GIS_Calculated_Acres"),
    "year_built": ("taxYearBui", "AYB", "YearID", "structyear", "YEARBLT",
                   "YEAR_BUILT", "YearBuilt", "year_built", "EFFYR",
                   # coastal NC: Carteret=Y_BLT_HOUSE, Brunswick=ActualYearBuilt,
                   # Dare(WFS)=yrblt
                   "Y_BLT_HOUSE", "ActualYearBuilt", "yrblt"),
    "bedrooms": ("BEDROOMS", "BedRooms", "Bedrooms", "BEDS", "XBEDRM",
                 "Num_Bedrms"),  # Montgomery NC webgis.net
    "bathrooms": ("BATHRMS", "BATHS", "Bathrooms", "FullBaths", "BathRoom",
                  "XBATHS", "Num_Baths"),  # Montgomery NC webgis.net
    "living_sqft": ("HEATED_SQ_", "SQFEET", "TotLiving", "TotalLiving", "BLDGSQFT",
                    "BUILDING_S", "HeatedSqFt", "BLDGSF",
                    # coastal NC: Carteret=HtdSqFt, Onslow=HEATEDSQUAREFEET,
                    # Pender=HEAT_SQ_FT, Dare(WFS)=sfla
                    "HtdSqFt", "HEATEDSQUAREFEET", "HEAT_SQ_FT", "sfla",
                    "FinishedAr"),  # Montgomery NC webgis.net
    "tax_value": ("TAXMKTVAL", "FAIRMKTVAL", "MRKT_VALUE", "Total", "parval",
                  "presentval", "TotalVal", "TotalValue", "Tot_Val", "AppraisalValue",
                  "TOTAL_VAL",
                  # coastal NC: Onslow=TAXMARKETVALUE, Dare(WFS)=aprtot
                  "TAXMARKETVALUE", "aprtot",
                  # SC SCDOT: Pickens=ACTUALVAL, Charleston=APPRAISAL,
                  # Beaufort=Appraised, Laurens=Tota_Mark/Total_Val. (Anderson's
                  # MRKT_VALUE + Georgetown's Land/Imp sum are already covered.)
                  "ACTUALVAL", "APPRAISAL", "Appraised", "Tota_Mark", "Total_Val",
                  # Oconee=CURRENT_VA (total appraised, 560 leads value 3%->99%).
                  # NOT TOTALASMT — that's the annual assessed/levy figure, would corrupt ARV.
                  "CURRENT_VA",
                  # Gaston county layer 11 = FMV_TOTAL (TOTVAL is the same
                  # figure on the older city layer); Cleveland = COUNTY_TOTAL_VALUE.
                  "FMV_TOTAL", "TOTVAL", "COUNTY_TOTAL_VALUE",
                  # SC county-native (2026-08-12): Beaufort=GisFile_Appraised.
                  "GisFile_Appraised",
                  # Horry (2026-10-02): HorryCountyGISApp layer 24 total market
                  # value (AssessedProp is the taxable/assessed figure, lower by
                  # SC's 4%/6% assessment ratio — MarketProp matches the "total
                  # appraised" semantics of the other GisFile_Appraised-style
                  # aliases above).
                  "MarketProp",
                  "TotASVCur",  # Montgomery NC webgis.net (total assessed value)
                  # SC Hampton (2026-12-02, SC_GIS): Tot_Market_Appr is the real
                  # appraised figure. NOT Tot_Assesd_Value — live-confirmed that's
                  # the SC 4%/6% owner-occupancy RATIO of Tot_Market_Appr (e.g.
                  # $90,500 appr -> $3,620 assessed = 4.00%), the same class of
                  # trap already flagged for Aiken/Oconee above.
                  "Tot_Market_Appr"),
    "deed_book": ("DEEDBK", "Deed_Book", "DEED_BK", "DeedBook", "DB",
                  # SC SCDOT: Charleston=DEED_BOOK_, Anderson=DBOOK,
                  # Beaufort=Book, Laurens=DEEDBOOK
                  "DEED_BOOK_", "DBOOK", "Book", "DEEDBOOK",
                  # Gaston county layer 11 = DEED_BOOK; Cleveland = COUNTY_DEED
                  "DEED_BOOK", "COUNTY_DEED",
                  "GisFile_Book"),  # SC Beaufort county-native (2026-08-12)
    "deed_page": ("DEEDPG", "Deed_Page", "PAGE", "DeedPage", "DP",
                  # SC SCDOT: Anderson=DPAGE, Beaufort=Page, Laurens=DEEDPAGE
                  "DPAGE", "Page", "DEEDPAGE",
                  # Gaston county layer 11 = DEED_PAGE; Cleveland = COUNTY_PAGE
                  "DEED_PAGE", "COUNTY_PAGE",
                  "GisFile_Page"),  # SC Beaufort county-native (2026-08-12)
    "sale_date": ("SaleDate", "SALEDATE", "DEED_YEAR", "SaleYear", "Sale_Year",
                  # SC SCDOT: Pickens=SALEDT (epoch ms), Charleston=RECORDED_D
                  # (epoch ms; DOC_DATE is the instrument date), Anderson=SALE_YEAR,
                  # Laurens=TransferDa. (Beaufort/Georgetown SaleDate already above.)
                  # Epoch-ms values stringify to a 13-digit value that
                  # valuation.amortize._as_date already parses.
                  "SALEDT", "RECORDED_D", "SALE_YEAR", "TransferDa",
                  # Coastal SC county-native (2026-10-02): Beaufort=GisFile_SaleDate
                  # (string "m/d/yyyy"); Charleston's county-native layer (61) uses
                  # RECORDED_DATE (epoch-ms) — a DIFFERENT, differently-prefixed
                  # field from the dead SCDOT-era RECORDED_D already aliased above.
                  "GisFile_SaleDate", "RECORDED_DATE",
                  "TransDate"),  # Montgomery NC webgis.net (YYYYMMDD int)
    "sale_amount": ("SaleAmount", "SALEAMT", "SalePrice", "Sale_Price",
                    # SC SCDOT: Pickens=SALEP, Charleston/Anderson=SALE_PRICE,
                    # Laurens=Considerat (True_Sale is a Y/N flag, not an amount).
                    # (Beaufort/Georgetown SalePrice already above.)
                    "SALEP", "SALE_PRICE", "Considerat",
                    # Gaston county layer 11
                    "SALESAMT",
                    # Beaufort county-native (2026-10-02)
                    "GisFile_SalePrice",
                    "SalesAmt"),  # Montgomery NC webgis.net
    "zoning": ("Zoning", "ZONING", "ZONE", "ZoneCode", "zone_code", "PRIM_ZONE"),
    "land_value": ("landval", "Land", "LANDVAL", "LandValue", "Land_Val",
                   "FMV_LAND", "COUNTY_LAND_VALUE",
                   "LandASVCur"),  # Montgomery NC webgis.net
    "improvement_value": ("improvval", "Dwelling", "BLDG_VAL", "ImpValue",
                          "Improvement", "STRUCT_VAL",
                          "FMV_IMPRV", "COUNTY_BUILDING_VALUE",
                          "ImpMajASVC"),  # Montgomery NC webgis.net (ImpMisASVC unaliased)
    # The PROPERTY's city and ZIP (both callers write li.city / li.zip_code). MAIL_CITY and
    # MAIL_ZIP were in these two lists until 2026-10-06: Carteret's MAIL_CITY put
    # "WASHINGTON" (a federal owner's DC mailing city) on all 40 of 40 live-sampled
    # parcels. A mailing column is never the property's city, so they are gone; layers
    # whose bare CITY/ZIP columns are themselves the mailing block are handled by
    # situs_view() below.
    "city": ("CITY", "City", "PROP_CITY"),
    "zip": ("ZIP", "Zip", "PROP_ZIP", "ZIPCODE", "ZipCode"),
    # Beaufort county-native only (2026-10-02, docs/sc_gis_endpoints_coastal.md):
    # a senior/legal-residence exemption code. No other county layer audited so
    # far publishes an equivalent column, so this is a single-alias role for now.
    # "0" (no exemption on file) is already filtered out by _pick's "falsy"
    # check below, so only a genuine non-zero exemption code is ever written.
    "exemption": ("GisFile_Exemption",),
    # Combined "book-page" deed references that are a SINGLE field (not separate
    # deed_book/deed_page columns) and must be split on '-' before use: Georgetown
    # LegalReference ("4964-237") and Charleston DEED_BOOK_PAGE ("1152-771").
    # Only consulted by _apply_attrs when the plain deed_book/deed_page aliases
    # above found nothing.
    "deed_combined": ("LegalReference", "DEED_BOOK_PAGE"),
}


# ---- Owner-MAILING blocks on audited county layers ------------------------------
#
# Every generic situs picker in this package (_apply_attrs here, enrichment_address_
# backfill, enrichment_parcel_lookup, enrichment_gis_attrs, enrichment_situs_address,
# enrichment_address_owner_v2 and the name resolver through them) reads a county
# layer's attribute bag through case-insensitive alias lists such as "ADDRESS",
# "StreetAddress", "CITY" and "ZIP". On several layers those exact names are the
# OWNER'S MAILING block, not the parcel's location. Running each picker on 40 live
# records per layer (2026-10-06) showed:
#
#   Buncombe NC property_bc_dis  Address/CityName/State/Zipcode are the owner's mailing
#       address (36 ASHER LN situs; a parcel whose owner mails from Pittsburgh PA shows
#       "120 BEECH ST"); `City` is a jurisdiction code ("CAS"). Situs exists only as
#       HouseNumber/NumberSuffix/direction/streetname/StreetType/PostDirection. All six
#       pickers wrote the mailing street on 40/40 records, four of them the mailing ZIP.
#   Spartanburg SC CAMA_Parcels  StreetAddress/City/State/Zip = mailing (the parcel_cache
#       comment of 2026-09-13 measured 44% absentee). enrichment_gis_attrs lists
#       "StreetAddress" first and wrote the mailing street on 40/40.
#   Lincoln NC TaxParcelViewer   ADDRESS1/ADDRESS2/CITY/STATE/ZIP = mailing (a Lincoln
#       parcel "in" LAKE LURE); PHYSICALADDR is the situs. The LIKE-field detector fell
#       through to ADDRESS1, the first field containing "addr".
#   Transylvania NC Parcels      ADDRESS_1 = the second owner's NAME, ADDRESS_2/3 +
#       CITY/STATE/ZIP_CODE = mailing; no situs column at all.
#   Pender NC Layers/4           ADDR/CITY/STATE/ZIP = mailing; PROPERTY_ADDRESS = situs.
#   Pickens SC Open_data/6       ADD1/CITY/STATE/ZIP = mailing; LOCADD/LOCCITY/LOCZIP = situs.
#   Georgetown SC Energov/2      BillingAddress(2)/City/State/ZipCode = mailing (billing);
#       situs is StreetNumber + StreetName.
#   Carteret NC Parceldata/0     MAIL_* = mailing; PropertyAddress/SITE_CITY = situs.
#
# Burke, Cleveland, Gaston, Henderson, McDowell, Mecklenburg, Mitchell, Polk, NC OneMap,
# Anderson, Beaufort, Colleton and Laurens were checked the same way and the pickers
# already land on situs there.
#
# A schema is recognised by a SIGNATURE of field names that only that layer carries, so
# the attribute bag alone is enough (most pickers never see the URL). `mailing` names the
# columns a situs picker must never read; `situs` is the single situs column (None when
# the layer has none); `situs_parts` builds a situs from split columns; `city`/`zip` name
# the situs city/zip columns, injected as PROP_CITY/PROP_ZIP (keys every picker knows).
_LAYER_SCHEMAS: tuple[dict, ...] = (
    {"name": "buncombe_property_bc_dis",
     "sig": ("pinnum", "cityname", "housenumber", "streetname"),
     "mailing": ("address", "cityname", "state", "zipcode", "careof", "city"),
     "situs": None,
     "situs_parts": ("HouseNumber", "NumberSuffix", "direction", "streetname",
                     "StreetType", "PostDirection"),
     # No situs city/ZIP on this layer. When the owner's mailing street IS the situs
     # street (owner-occupied), the mailing city/ZIP are the property's postal city/ZIP.
     "owner_occupied_city_zip": ("Address", "CityName", "State", "Zipcode")},
    {"name": "spartanburg_cama_parcels",
     "sig": ("streetaddress", "streetcommunity", "propertylocation"),
     "mailing": ("streetaddress", "city", "state", "zip"),
     "situs": "PropertyLocation", "situs_parts": ("StreetNumber", "StreetName"),
     "city": "StreetCommunity", "zip": "StreetZip"},
    {"name": "lincoln_taxparcelviewer",
     "sig": ("physicaladdr", "address1", "streetnum"),
     "mailing": ("address1", "address2", "city", "state", "zip"),
     "situs": "PHYSICALADDR"},
    {"name": "transylvania_parcels",
     "sig": ("address_3", "legal_addr"),
     "mailing": ("address_1", "address_2", "address_3", "city", "state", "zip_code"),
     "situs": None},
    {"name": "pender_layers_4",
     "sig": ("property_address", "addr", "city"),
     "mailing": ("addr", "city", "state", "zip"),
     "situs": "PROPERTY_ADDRESS"},
    {"name": "pickens_open_data",
     "sig": ("locadd", "add1"),
     "mailing": ("add1", "add2", "city", "state", "zip"),
     "situs": "LOCADD", "city": "LOCCITY", "zip": "LOCZIP"},
    {"name": "georgetown_energov",
     "sig": ("billingaddress", "streetnumber", "streetname"),
     "mailing": ("billingaddress", "billingaddress2", "city", "state", "zipcode"),
     "situs": None, "situs_parts": ("StreetNumber", "StreetName")},
    {"name": "carteret_parceldata",
     "sig": ("propertyaddress", "mail_city", "site_city"),
     "mailing": ("mail_address1", "mail_address2", "mail_city", "mail_state",
                 "mail_zi5", "mail_zi4", "fullmailingaddress"),
     "situs": "PropertyAddress", "city": "SITE_CITY"},
)

#: NC/SC "no house number assigned" sentinels in a split house-number column ("0", "00",
#: "99999"). A road with no number is not a building's address.
_NO_HOUSE_NUMBER_RE = re.compile(r"^(?:0+|9{4,})$")


def layer_schema(field_names) -> dict | None:
    """The audited schema (see _LAYER_SCHEMAS) whose signature fields are all present in
    `field_names` (any case), or None for a layer that is not registered."""
    have = {str(f).lower() for f in field_names}
    for s in _LAYER_SCHEMAS:
        if all(f in have for f in s["sig"]):
            return s
    return None


def _ci_get(attrs: dict[str, Any], field: str | None) -> Any:
    if not field:
        return None
    if field in attrs:
        return attrs[field]
    fl = field.lower()
    for k, v in attrs.items():
        if k.lower() == fl:
            return v
    return None


def _clean_part(v: Any) -> str:
    s = "" if v is None else str(v).strip()
    return "" if s in ("<Null>", "NULL", "None") else re.sub(r"\s+", " ", s)


def split_situs(attrs: dict[str, Any], parts) -> str | None:
    """A situs street line from split columns, the first being the house number. None when
    the house number is missing or a no-number sentinel, or no street name is present."""
    vals = [_clean_part(_ci_get(attrs, p)) for p in parts]
    if not vals or not vals[0] or _NO_HOUSE_NUMBER_RE.match(vals[0]):
        return None
    vals[0] = vals[0].lstrip("0") or vals[0]
    if not any(any(ch.isalpha() for ch in v) for v in vals[1:]):
        return None
    return " ".join(v for v in vals if v) or None


def _records_at_address(results: list[dict[str, Any]], street: str, city: str | None = None,
                        zip_code: str | None = None, addr_field: str | None = None
                        ) -> list[dict[str, Any]]:
    """The records whose own situs is `street`: same house number and whole street name. The
    query that found them matched substrings ('1 ELM' is inside '11 ELM ST'), so no record is
    used on the query alone. A record with no readable situs is not a match. Where the record
    states a situs ZIP or city and the row has one, they must not disagree."""
    out = []
    for r in results:
        view = situs_view(r)
        sites = [_pick(view, FIELD_ALIASES["site_address"]), r.get("_queried_situs")]
        # explicit physical-situs columns only (the generic ADDRESS names can be mailing)
        explicit = _ADDR_FIELD_CANDIDATES[:_ADDR_FIELD_CANDIDATES.index("LocAddr") + 1]
        sites += [_pick(view, (c,)) for c in explicit]
        if addr_field and not addr_field.startswith("__concat:"):
            sites.append(_pick(view, (addr_field,)))
        if "HouseNumber" in r:
            sites.append(_stitch_situs(r))
        elif "StreetNumber" in r:
            sites.append(_stitch_situs(r, ("StreetNumber", "StreetName")))
        if not any(exact_house_street(street, s, city=city) for s in sites if s):
            continue
        rz = str(view.get("PROP_ZIP") or "").strip()[:5]
        lz = str(zip_code or "").strip()[:5]
        if rz.isdigit() and len(rz) == 5 and lz and rz != lz:
            continue
        rc = str(view.get("PROP_CITY") or "").strip().casefold()
        if rc and city and not (rz and lz) and rc != str(city).strip().casefold():
            continue
        out.append(r)
    return out


def _one_parcel(matches: list[dict[str, Any]]) -> bool:
    """True when the matching records are one parcel (one record, or one parcel id)."""
    if len(matches) == 1:
        return True
    ids = {str(_pick(r, FIELD_ALIASES["parcel_id"]) or "").strip() for r in matches}
    return len(ids) == 1 and "" not in ids


def _street_key(s: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


def situs_view(attrs: dict[str, Any]) -> dict[str, Any]:
    """A copy of a county layer's attribute bag that a generic situs picker can read safely.

    For a registered layer (_LAYER_SCHEMAS) the owner-mailing columns are removed, a split
    situs is stitched into SITUS_ADDR, and the layer's situs city/ZIP are copied to
    PROP_CITY/PROP_ZIP. An unregistered bag is returned as an unchanged copy. The input is
    never modified, so callers that stash the full bag (raw['gis_attrs_full']) still keep
    the mailing block for the owner-mailing enrichers.
    """
    if not isinstance(attrs, dict):
        return {}
    schema = layer_schema(attrs.keys())
    if schema is None:
        return dict(attrs)
    drop = set(schema["mailing"])
    view = {k: v for k, v in attrs.items() if k.lower() not in drop}
    situs = _clean_part(_ci_get(attrs, schema.get("situs"))) if schema.get("situs") else ""
    if not situs and schema.get("situs_parts"):
        situs = split_situs(attrs, schema["situs_parts"]) or ""
    # Under SITUS_ADDR, a key every picker's alias list carries (Lincoln's PHYSICALADDR is
    # in none of them), unless a caller already put a situs there.
    if situs and not _ci_get(view, "SITUS_ADDR"):
        view["SITUS_ADDR"] = situs
    for key, col in (("PROP_CITY", schema.get("city")), ("PROP_ZIP", schema.get("zip"))):
        v = _clean_part(_ci_get(attrs, col)) if col else ""
        if v and v not in ("0",) and not _ci_get(view, key):
            view[key] = v
    occ = schema.get("owner_occupied_city_zip")
    if occ and situs:
        m_street, m_city, m_state, m_zip = (_clean_part(_ci_get(attrs, f)) for f in occ)
        if m_street and _street_key(m_street) == _street_key(situs) and \
                (not m_state or m_state.upper() in ("NC", "SC")):
            if m_city and not _ci_get(view, "PROP_CITY"):
                view["PROP_CITY"] = m_city
            if m_zip and not _ci_get(view, "PROP_ZIP"):
                view["PROP_ZIP"] = m_zip
    return view


def situs_city_zip(attrs: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    """(street, city, zip) of the PROPERTY from a registered layer's attribute bag, never the
    owner's mailing block. Used by scrapers that read a registered layer directly
    (counties_nc.buncombe_elderly)."""
    v = situs_view(attrs)
    street = _clean_part(_ci_get(v, "SITUS_ADDR")) or None
    schema = layer_schema(attrs.keys())
    if not street and schema and schema.get("situs"):
        street = _clean_part(_ci_get(v, schema["situs"])) or None
    city = _clean_part(_ci_get(v, "PROP_CITY")) or None
    z = re.sub(r"\D", "", _clean_part(_ci_get(v, "PROP_ZIP")))[:5] or None
    return street, city, (z if z and len(z) == 5 else None)


def _clean_numeric_str(v: Any) -> Any:
    """Strip thousands-commas/currency symbols a layer may format a numeric
    field with as plain text (e.g. SC Hampton's Tot_Market_Appr publishes
    "90,500" as esriFieldTypeString, not a number) -- float("90,500") raises
    ValueError, silently dropping the value under the surrounding try/except.
    A no-op for values that are already numeric or have nothing to strip."""
    if isinstance(v, str):
        return v.replace(",", "").replace("$", "").strip()
    return v


def _pick(attrs: dict[str, Any], candidates: tuple[str, ...]) -> Any:
    """Return the first non-empty value among a list of candidate keys (case-insensitive)."""
    if not isinstance(attrs, dict):
        return None
    norm = {k.lower(): v for k, v in attrs.items()}
    for cand in candidates:
        v = norm.get(cand.lower())
        if v not in (None, "", 0, "0", "<Null>"):
            return v
    return None


def _concat_fields(sentinel: str) -> tuple[str, ...]:
    """Parse a ``__concat:A+B+C__`` addr_field sentinel into its component fields."""
    inner = sentinel.split("__concat:", 1)[1].rstrip("_")
    return tuple(p for p in inner.split("+") if p)


def _stitch_situs(
    attrs: dict[str, Any], fields: tuple[str, ...] | None = None
) -> str | None:
    """Rebuild a full situs from component fields for layers with no single
    situs column.

    ``fields`` lists the component columns in address order; the FIRST is the
    house number (leading zeros stripped), and a component whose name contains
    'name' is required (that is the street). Defaults to Brunswick's layout
    (HouseNumber/StreetDirection/StreetName/StreetType); Georgetown passes
    (StreetNumber/StreetName). Join the non-empty, non-null parts in order.
    """
    if fields is None:
        fields = ("HouseNumber", "StreetDirection", "StreetName", "StreetType")
    parts: list[str] = []
    name_val = ""
    for i, fld in enumerate(fields):
        v = str(attrs.get(fld) or "").strip()
        if not v or v == "<Null>":
            continue
        if i == 0:
            v = v.lstrip("0")  # house number
        if "name" in fld.lower():
            name_val = v
        parts.append(v)
    if not name_val:
        return None
    return " ".join(parts)


def _split_combined_deed(val: str) -> tuple[str | None, str | None]:
    """Split a combined 'book-page' deed reference on its FIRST '-'.

    Georgetown's LegalReference ("4964-237") and Charleston's DEED_BOOK_PAGE
    ("1152-771") each publish book+page as one field instead of two separate
    columns. Returns (book, page), or (None, None) when the value has no
    dash to split on (so a malformed/blank value never produces a bogus book
    with an empty page).
    """
    v = (val or "").strip()
    if "-" not in v:
        return None, None
    book, _, page = v.partition("-")
    book, page = book.strip(), page.strip()
    return (book or None, page or None)


def _repair_cleveland(attrs: dict[str, Any]) -> None:
    """Undo Cleveland's upstream 20-char CAMA truncation, in place.

    Cleveland's Basemap/Parcels layer joins a CAMA extract whose COUNTY_ADDRESS,
    COUNTY_OWNER_1 and COUNTY_MAILING_ADDRESS columns are hard-capped at 20
    characters. Measured over all 70,059 rows (2026-08-03): 9,032 / 23,539 /
    11,893 rows sit at exactly len 20 and not one row of any of the three
    exceeds it, which is the signature of a fixed-width cap rather than
    genuinely short values.

    Two of the three have an untruncated sibling column on the SAME layer:
      COUNTY_ADDRESS  -> LOCATE_ADDRESS (max len 34; recovers 6,011 of the 8,547
                         truncated-and-comparable rows, 70.3%)
      COUNTY_OWNER_1  -> GIS_Owner1     (max len 50; differs on 28,757 rows,
                         20,796 of which are longer than 20 chars)
    We take the sibling only when it is strictly LONGER, so a blank or
    abbreviated sibling can never downgrade a good value.

    COUNTY_MAILING_ADDRESS has NO untruncated sibling anywhere on this service —
    17.1% of mailing street lines stay clipped. COUNTY_CITY/STATE/ZIP are not
    truncated (max 15/2/10), so the mail piece still routes; it is the street
    line that may be short. That is a genuine upstream wall, not a bug here.
    """
    def _better(dst: str, src: str) -> None:
        cur = str(attrs.get(dst) or "").strip()
        alt = str(attrs.get(src) or "").strip()
        if alt and alt != "<Null>" and len(alt) > len(cur):
            attrs[dst] = alt

    _better("COUNTY_ADDRESS", "LOCATE_ADDRESS")
    _better("COUNTY_OWNER_1", "GIS_Owner1")
    _better("COUNTY_OWNER_2", "GIS_Owner2")


def _cohort_flags(attrs: dict[str, Any]) -> dict[str, bool]:
    """Derive the vacant / absentee / owner-changed cohorts from a parcel row.

    Verified live against Gaston's 117,565-row layer with returnCountOnly
    (2026-08-03):
        vacant                     VacantImpro='Vacant'          21,380
        absentee                   CURR_STATE not in ('NC','')   10,340
        vacant AND absentee                                       2,962
        owner changed this year    PRVYRNAME1 <> CURR_NAME1       4,764

    Only emitted when the underlying column is actually present, so a county
    without the column gets no flag rather than a false negative. `absentee`
    deliberately excludes the 43 blank-state rows: a blank mailing state is
    unknown, not out-of-state. (Counting blanks as absentee is what turns the
    verified 10,340 into 10,383 / the 2,962 both-cohort into 2,997.)
    """
    out: dict[str, bool] = {}

    vac = attrs.get("VacantImpro")
    if vac not in (None, "", "<Null>"):
        out["vacant"] = str(vac).strip().upper() == "VACANT"

    state = attrs.get("CURR_STATE")
    if state is not None:
        st = str(state).strip().upper()
        if st and st != "<NULL>":
            out["absentee"] = st != "NC"

    prev = str(attrs.get("PRVYRNAME1") or "").strip()
    curr = str(attrs.get("CURR_NAME1") or "").strip()
    if prev and curr:
        out["owner_changed"] = prev.upper() != curr.upper()

    return out


# Counties whose out_fields actually requests VacantImpro/CURR_STATE/PRVYRNAME1 -- grepped
# 2026-10-16, exactly one hit, Gaston's own config above. A county added here without that
# source field would just get {} from _cohort_flags every time, same as today.
_COHORT_FLAG_COUNTIES = frozenset({"Gaston"})


def _missing_cohort_flags(li: Listing) -> bool:
    """True when `li` is in a county _cohort_flags can actually populate, and hasn't had it
    run yet.

    2026-10-16: enrich()'s parcel-cache fast path (below) returns before EVER calling
    _apply_attrs/_cohort_flags whenever a lead's parcel_id already has owner+value filled (a
    cache hit covers that) -- so the vacant/absentee/owner_changed cohorts, which the cache
    does NOT carry (its own SQLite schema has no VacantImpro-equivalent column; checked
    directly), silently never land for ANY row that takes the fast path. Confirmed live: the
    exact row this was traced on (Gaston 107 Thomas St) proved VacantImpro='Improved' sits
    right there in the live ArcGIS response and _cohort_flags computes the correct
    {vacant: False, absentee: False, owner_changed: False} from it in isolation, yet the
    real enrich() run on that same row short-circuited at the cache hit and _apply_attrs was
    never even called -- confirmed via a trace that proved that function was never entered.

    Gated to `_COHORT_FLAG_COUNTIES` (today just Gaston) and to rows that don't already carry
    the flags, specifically so this is a one-time per-row catch-up live query, not a standing
    tax -- once `_cohort_flags` has run for a row (flags stamped, even all-False), this goes
    back to False and the fast path resumes normally on every later run. This must NOT be
    loosened to "any county" or "every run": the fast path's whole reason to exist is a
    previously-measured ~6.8h uncapped runtime across ~48k leads when every one of them paid
    for a live query (2026-08-14)."""
    county = (li.county or "").replace(" County", "").strip()
    if county not in _COHORT_FLAG_COUNTIES:
        return False
    gis = li.raw.get("gis") if isinstance(li.raw, dict) else None
    return not (isinstance(gis, dict) and "vacant" in gis)


# Counties whose LOCAL parcel_cache is confirmed to carry owner/value/acreage but
# NEVER bedrooms/bathrooms/living_sqft -- checked live 2026-11-28: Montgomery's
# cache (data/parcel_cache/montgomery.sqlite, 60,777 rows) has living_sqft NULL on
# every single row and no bedrooms/bathrooms column at all, even though the live
# webgis.net layer carries real Num_Bedrms/Num_Baths/FinishedAr data (confirmed:
# 229 Porters Glen Ln is 4bd/5ba/7,607sqft there, per the NC_GIS entry added this
# same day). Same exact problem _missing_cohort_flags documents for Gaston's
# vacant/absentee cohorts -- the fast path below returns on a cache hit before
# _apply_attrs (and this file's new Montgomery FIELD_ALIASES) ever run.
_CAMA_DETAIL_COUNTIES = frozenset({"Montgomery"})


def _missing_cama_detail(li: Listing) -> bool:
    """True when `li` is in a county whose parcel_cache entry never carries
    bedrooms/bathrooms/living_sqft, those fields are still empty on `li`, AND a
    live catch-up query for them hasn't been attempted yet.

    One-time per row, like _missing_cohort_flags: once attempted,
    raw['gis']['cama_detail_checked'] is stamped (see one()'s NC_GIS branch)
    regardless of whether the live query actually found anything, so a genuinely
    CAMA-sparse parcel (e.g. a vacant lot -- confirmed live: 2 of 3 sampled
    Montgomery parcels have YearBuilt=0/FinishedAr=0/Num_Baths=0/Num_Bedrms=0,
    which maybe() correctly treats as absent, not a real zero-bedroom house) is
    never re-queried every run forever."""
    county = (li.county or "").replace(" County", "").strip()
    if county not in _CAMA_DETAIL_COUNTIES:
        return False
    if li.bedrooms or li.bathrooms or li.living_sqft:
        return False
    gis = li.raw.get("gis") if isinstance(li.raw, dict) else None
    return not (isinstance(gis, dict) and gis.get("cama_detail_checked"))


def _street_keywords(street: str) -> str:
    """Pull the most distinctive token from an address for LIKE matching."""
    # Drop leading number + directional + suffix; pick longest remaining word.
    s = re.sub(r"^\d+\s*", "", street)
    s = re.sub(
        r"\b(N|S|E|W|NE|NW|SE|SW|North|South|East|West|"
        r"St|Street|Rd|Road|Ave|Avenue|Dr|Drive|Ln|Lane|"
        r"Ct|Court|Blvd|Boulevard|Hwy|Highway|Pl|Place|Way|Trl|Trail|"
        r"Pkwy|Parkway|Cir|Circle|Terr|Terrace|Hl|Hill)\b\.?",
        "",
        s,
        flags=re.I,
    )
    tokens = [t.strip(".,#") for t in s.split() if len(t) > 2]
    return max(tokens, key=len, default=s.strip())


# ---- Core query ------------------------------------------------------------------

_FIELD_CACHE: dict[str, list[str]] = {}

# Address-like field name candidates (in priority order). PHYSICAL/SITUS fields
# come FIRST so a layer that also exposes an owner-mailing field (e.g. Gaston's
# CURR_ADDR1 = out-of-state owner mailing) never wins the situs slot — we want
# the property's physical address, not where the (often absentee) owner gets mail.
_ADDR_FIELD_CANDIDATES = (
    # explicit physical-situs fields, highest priority
    "PHYSSTRADD", "PHYSADDR", "PHYS_ADDR", "PHYADDR", "PHYSICAL_STREET_ADDRESS",
    "SITE_ADDR", "SITE_ADDRESS", "Site_Address", "siteadd", "SITUS", "SITUS_ADDR",
    "situsaddress1", "PrimarySitusAddress", "SitusAddress", "LOCADD", "LOCADDR",
    "LOCATION_ADDR", "LocAddr",
    # generic property-address fields
    "PROPADDR", "PROPERTY_ADDRESS", "PropertyLocation", "Property_Address",
    "PROP_LOC", "PROP_ADDR", "txt_propaddr", "FULLADDR",
    # last-resort generic street fields (a mailing field could share these, so
    # they rank below every situs field above)
    "ADDRESS_1", "ADDRESS", "ADDR", "STREET_ADDR", "STREET", "StreetAddress",
    "MailAddr",
)

# Substrings that mark a field as an OWNER-MAILING address (never a situs).
_MAILING_FIELD_MARKERS = ("mail", "owner", "curr_addr", "curraddr", "jan1",
                          "ownaddr", "own_addr", "taxaddr", "tax_addr")


async def _detect_addr_field(c: httpx.AsyncClient, base_url: str) -> str | None:
    """Hit the layer's ?f=json once, find the most likely address field."""
    if base_url in _FIELD_CACHE:
        fields = _FIELD_CACHE[base_url]
    else:
        layer_url = base_url.rsplit("/query", 1)[0]
        try:
            # asyncio.wait_for is a hard wall-clock backstop on top of httpx's own
            # timeout=: httpx/httpcore's timeout only bounds each individual
            # connect/read/write operation, not the total request, so a peer that
            # trickles data slowly enough (without ever finishing) can hang past
            # it indefinitely — see enrichment_parcel_from_geo._arc_query's
            # _ARC_HARD_TIMEOUT_S comment for the live incident this guards
            # against (an ArcGIS connection stuck ESTABLISHED for 4.5+ minutes).
            r = await asyncio.wait_for(
                c.get(layer_url, params={"f": "json"}, timeout=15.0), timeout=15.0
            )
            if r.status_code != 200:
                return None
            data = r.json()
            fields = [f["name"] for f in data.get("fields", []) if "name" in f]
            _FIELD_CACHE[base_url] = fields
        except (httpx.HTTPError, ValueError, TimeoutError):
            return None
    # A registered layer (see _LAYER_SCHEMAS) names its own situs column, or None when it
    # has only split situs columns. Name-based guessing there lands on the owner's
    # mailing street: Lincoln's ADDRESS1, Buncombe's Address (verified live 2026-10-06).
    schema = layer_schema(fields)
    if schema is not None:
        return schema.get("situs")
    # Match against known candidates (case-insensitive). A candidate that is an
    # owner-mailing field on THIS layer is skipped so situs always wins.
    field_lower = {f.lower(): f for f in fields}
    for cand in _ADDR_FIELD_CANDIDATES:
        cl = cand.lower()
        if cl in field_lower and not any(m in cl for m in _MAILING_FIELD_MARKERS):
            return field_lower[cl]
    # Fallback: any addr/street/situs field that is NOT an owner-mailing field.
    for f in fields:
        flow = f.lower()
        if ("addr" in flow or "street" in flow or "situs" in flow) and \
                not any(m in flow for m in _MAILING_FIELD_MARKERS):
            return f
    return None


async def _arcgis_query(
    c: httpx.AsyncClient,
    base_url: str,
    addr_field: str | None,
    street: str,
    house_no: str | None = None,
    out_fields: str = "*",
) -> list[dict[str, Any]]:
    """Run an address LIKE query, auto-detecting the address field if needed.

    Returns list of dicts with both 'attributes' and a derived '_centroid' (lat,lng)
    when geometry is available.

    `out_fields` defaults to "*" for the counties whose alias coverage depends on
    pulling whatever the layer happens to expose. Counties wired with an explicit
    column list pass it here so the request names exactly the fields we consume —
    that is the standing safeguard against a county quietly publishing a
    sensitive column (Lincoln NC has historically exposed TCSSN1/TCSSN2 on a
    public layer) and having it land in li.raw via a blanket "*".
    """
    # Some layers have no single situs column (Brunswick, Georgetown). Match on
    # the street-name component only and rebuild the full situs from the parsed
    # component fields on read.
    concat_situs = isinstance(addr_field, str) and addr_field.startswith("__concat:")
    concat_fields: tuple[str, ...] = ()
    if concat_situs:
        concat_fields = _concat_fields(addr_field)
        addr_field = next(
            (f for f in concat_fields if "name" in f.lower()), concat_fields[-1]
        )

    if not addr_field:
        addr_field = await _detect_addr_field(c, base_url)
    if not addr_field:
        return []

    keyword = _street_keywords(street)
    if not keyword:
        return []
    def _like(pat: str) -> str:
        return f"UPPER({addr_field}) LIKE UPPER('{pat.replace(chr(39), chr(39)+chr(39))}')"

    wheres = []
    if house_no and concat_situs and concat_fields and concat_fields[0] != addr_field:
        # Split-situs layer: pin the house number on its own column. Without it the
        # street-name LIKE alone returns the first 8 parcels on the road, and a long
        # road's real parcel is often not among them. A layer whose number column is
        # numeric answers this with an error, which falls through to the LIKE below.
        wheres.append(f"{concat_fields[0]}='{house_no}' AND " + _like(f"%{keyword}%"))
    if house_no and not concat_situs:
        # The anchored form first: '%1%ELM%' also returns 11 ELM ST and 100 ELM ST, and with
        # 8 rows per reply the row's own parcel may not be among them.
        wheres.append(_like(f"{house_no} %{keyword}%"))
        wheres.append(_like(f"%{house_no}%{keyword}%"))
    wheres.append(_like(f"%{keyword}%"))

    for where in wheres:
        params = {
            "where": where,
            "outFields": out_fields,
            "returnGeometry": "true",          # need centroid for map markers
            "outSR": "4326",                    # request WGS84 lat/lng directly
            "resultRecordCount": "8",
            "f": "json",
        }
        try:
            # See _detect_addr_field's comment above: httpx's timeout= alone does
            # not bound the total request, only each individual operation — the
            # wait_for is the actual ceiling.
            r = await asyncio.wait_for(
                c.get(base_url, params=params, timeout=20.0), timeout=20.0
            )
            if r.status_code != 200:
                continue
            data = r.json()
            if "error" in data:
                continue
            out: list[dict[str, Any]] = []
            for f in data.get("features", []):
                attrs = drop_sensitive(f.get("attributes", {}) or {})
                # Rebuild Brunswick's situs from its component fields and stash it
                # under a real situs key so _pick(site_address) resolves it.
                if concat_situs:
                    situs = _stitch_situs(attrs, concat_fields)
                    if situs:
                        attrs["SITUS_ADDR"] = situs
                # Cleveland ships a 20-char-truncated CAMA join; swap in the
                # untruncated sibling columns before any alias reads them.
                if "COUNTY_ADDRESS" in attrs or "COUNTY_OWNER_1" in attrs:
                    _repair_cleveland(attrs)
                # Centroid from polygon rings or point geometry
                geom = f.get("geometry") or {}
                cx = cy = None
                if "x" in geom and "y" in geom:
                    cx, cy = geom["x"], geom["y"]
                elif geom.get("rings"):
                    pts = [p for ring in geom["rings"] for p in ring]
                    if pts:
                        cx = sum(p[0] for p in pts) / len(pts)
                        cy = sum(p[1] for p in pts) / len(pts)
                if cx is not None and cy is not None:
                    attrs["_centroid"] = (cy, cx)  # (lat, lng) — outSR=4326 returns lng,lat
                # the column the query matched on (auto-detected above), for the
                # caller's exact-address check
                if not concat_situs and attrs.get(addr_field):
                    attrs["_queried_situs"] = attrs[addr_field]
                out.append(attrs)
            if out:
                return out
        except (httpx.HTTPError, ValueError, TimeoutError):
            continue
    return []


def _cql_escape(s: str) -> str:
    """Escape a literal for an OGC CQL string (single-quote doubling)."""
    return s.replace("'", "''")


async def _wfs_query(
    c: httpx.AsyncClient,
    cfg: dict[str, Any],
    street: str,
    house_no: str | None = None,
) -> list[dict[str, Any]]:
    """Query a GeoServer WFS county (e.g. Dare) by address.

    Uses GetFeature + CQL_FILTER LIKE on the configured addr_field and requests
    srsName=EPSG:4326 so geometry comes back as WGS84 we can centroid for markers.
    Returns the same attrs+_centroid dict shape as _arcgis_query so _apply_attrs
    works unchanged.
    """
    addr_field = cfg["addr_field"]
    keyword = _street_keywords(street)
    if not keyword:
        return []

    patterns = []
    if house_no:
        patterns.append(f"%{house_no}%{keyword}%")
    patterns.append(f"%{keyword}%")

    for pat in patterns:
        cql = f"{addr_field} LIKE '{_cql_escape(pat)}'"
        params = {
            "service": "WFS",
            "version": "2.0.0",
            "request": "GetFeature",
            "typeNames": cfg["type_names"],
            "outputFormat": "application/json",
            "srsName": "EPSG:4326",     # WGS84 lat/lng for map markers
            "CQL_FILTER": cql,
            "count": "8",
        }
        try:
            r = await asyncio.wait_for(
                c.get(cfg["url"], params=params, timeout=30.0), timeout=30.0
            )
            if r.status_code != 200:
                continue
            data = r.json()
            out: list[dict[str, Any]] = []
            for f in data.get("features", []):
                attrs = dict(f.get("properties", {}) or {})
                geom = f.get("geometry") or {}
                centroid = _geojson_centroid(geom)
                if centroid:
                    attrs["_centroid"] = centroid  # (lat, lng)
                out.append(attrs)
            if out:
                return out
        except (httpx.HTTPError, ValueError, TimeoutError):
            continue
    return []


def _geojson_centroid(geom: dict[str, Any]) -> tuple[float, float] | None:
    """Average all vertices of a GeoJSON geometry → (lat, lng) in WGS84.

    GeoJSON coordinate order is [lng, lat]; we return (lat, lng) to match the
    convention enrichment_geocode / _apply_attrs expect.
    """
    if not geom:
        return None
    coords = geom.get("coordinates")
    if coords is None:
        if "x" in geom and "y" in geom:
            return (geom["y"], geom["x"])
        return None
    xs: list[float] = []
    ys: list[float] = []

    def walk(node: Any) -> None:
        if (
            isinstance(node, (list, tuple))
            and len(node) >= 2
            and isinstance(node[0], (int, float))
            and isinstance(node[1], (int, float))
        ):
            xs.append(float(node[0]))
            ys.append(float(node[1]))
        elif isinstance(node, (list, tuple)):
            for sub in node:
                walk(sub)

    walk(coords)
    if not xs:
        return None
    return (sum(ys) / len(ys), sum(xs) / len(xs))


def _apply_attrs(li: Listing, attrs: dict[str, Any]) -> int:
    """Apply ArcGIS attributes to a Listing without overwriting good data.
    Returns number of fields newly populated."""
    filled = 0

    def maybe(field: str, val: Any) -> None:
        nonlocal filled
        if val in (None, "", 0, "0"):
            return
        cur = getattr(li, field, None)
        if cur in (None, "", 0):
            setattr(li, field, val)
            filled += 1

    # Coordinates (centroid of parcel polygon if we got geometry). Write the
    # precise parcel centroid when lat/lng is empty OR when the current point is a
    # COARSE county-seat centroid stamped by enrichment_geocode's Tier-4 fallback
    # (one courthouse coord shared by hundreds of leads). Without this override,
    # ~1079 parcel-bearing leads (sc_tax_delinquent / sc_rod_acclaim) keep the
    # shared seat coordinate, and enrichment_images refuses to attach an aerial on
    # a shared centroid — capping photo coverage. Never overwrite a precise point.
    centroid = attrs.get("_centroid")
    if centroid:
        try:
            new_lat, new_lng = float(centroid[0]), float(centroid[1])
        except (ValueError, TypeError):
            new_lat = None
        if new_lat is not None:
            from .enrichment_geocode import COUNTY_SEAT_CENTROIDS
            _seats = {(round(a, 3), round(b, 3)) for a, b in COUNTY_SEAT_CENTROIDS.values()}
            is_empty = not li.latitude and not li.longitude
            is_coarse_seat = bool(li.latitude and li.longitude) and \
                (round(li.latitude, 3), round(li.longitude, 3)) in _seats
            if is_empty or is_coarse_seat:
                li.latitude, li.longitude = new_lat, new_lng
                filled += 2

    # Situs street address. 2026-10-02 audit: _apply_attrs NEVER wrote this,
    # despite FIELD_ALIASES["site_address"] carrying every county's situs-style
    # column name -- every caller that needed it (enrichment_address_backfill,
    # enrichment_parcel_lookup) duplicated the same pick-and-filter logic
    # locally instead, and the one caller that didn't (sc_coastal_rosters.py's
    # _geo_enrich, which resolves a bare TMS via SCDOT and calls _apply_attrs
    # directly with no address of its own to start from) was confirmed live to
    # leave street_address null on 4/4 sampled rows even after a successful
    # lat/lng resolve. Centralizing the fill here closes that gap for every
    # current and future caller. Falls back to _stitch_situs for the two known
    # split-column layouts (Brunswick-style HouseNumber/StreetDirection/
    # StreetName/StreetType, Georgetown-style StreetNumber/StreetName) when no
    # single situs column is present. The two layouts share a "StreetName"
    # field name, so this must gate on which HOUSE-NUMBER field is actually
    # present (HouseNumber vs StreetNumber) rather than `or`-chaining the two
    # _stitch_situs calls -- an `or` would let the Brunswick-default call match
    # on "StreetName" alone against Georgetown-shaped attrs (no "HouseNumber"
    # key) and silently return the street name with the house number dropped.
    if not li.street_address:
        # situs_view: on a registered layer the owner-mailing columns are not readable
        # here (Buncombe's `Address` matched the "ADDRESS" alias on 40/40 live records).
        site = _pick(situs_view(attrs), FIELD_ALIASES["site_address"])
        if not site and layer_schema(attrs.keys()) is None:
            if "HouseNumber" in attrs:
                site = _stitch_situs(attrs)
            elif "StreetNumber" in attrs:
                site = _stitch_situs(attrs, ("StreetNumber", "StreetName"))
        if site:
            site_str = str(site).strip()
            site_upper = site_str.upper()
            # Same placeholder filter as enrichment_address_backfill._populate_from_attrs
            # (GIS placeholders for parcels with no registered address: raw land,
            # easements, ROW) -- kept identical so the two paths agree.
            is_placeholder = (
                "NO ADDRESS" in site_upper
                or site_upper in ("UNKNOWN", "NONE", "N/A", "TBD", "0")
                or site_upper.startswith("0 NO ")
                or site_str.strip() in ("", "0")
            )
            if not is_placeholder:
                maybe("street_address", site_str)

    # Only write parcel_id when we're confident in the address match. A wrong
    # parcel_id silently corrupts the dedupe key (which prefers parcel over
    # address) and can cause unrelated listings to merge.
    if attrs.get("_match_confident"):
        parcel_id = _pick(attrs, FIELD_ALIASES["parcel_id"])
        if parcel_id:
            pid = str(parcel_id).strip()
            # Reject only blank/placeholder values -- NOT by length. This used
            # to also reject anything under 5 chars on the theory that "real
            # APNs have meaningful structure" (guarding against a fuzzy address
            # match accidentally picking up a deed-book/page number instead of
            # a real parcel id). Live-disproven 2026-09-15: Cleveland County
            # NC's real `parno` field is a bare 4-digit int like '1020' for a
            # genuine, owned, assessed parcel -- the exact shape this gate was
            # rejecting. _match_confident already gates this write; length is
            # not a valid extra confidence signal on top of that.
            if pid and not pid.isspace() and pid not in ("0", "0.0"):
                maybe("parcel_id", pid)

    if not li.zoning:
        z = _pick(attrs, FIELD_ALIASES["zoning"])
        if z:
            maybe("zoning", str(z).strip())

    if not li.acreage:
        ac = _pick(attrs, FIELD_ALIASES["acreage"])
        if ac:
            try:
                maybe("acreage", float(ac))
            except (ValueError, TypeError):
                pass

    if not li.year_built:
        yb = _pick(attrs, FIELD_ALIASES["year_built"])
        if yb:
            try:
                yb_int = int(str(yb)[:4])
                if 1800 < yb_int < 2030:
                    maybe("year_built", yb_int)
            except (ValueError, TypeError):
                pass

    if not li.bedrooms:
        b = _pick(attrs, FIELD_ALIASES["bedrooms"])
        if b:
            try:
                maybe("bedrooms", float(b))
            except (ValueError, TypeError):
                pass

    if not li.bathrooms:
        b = _pick(attrs, FIELD_ALIASES["bathrooms"])
        if b:
            try:
                maybe("bathrooms", float(b))
            except (ValueError, TypeError):
                pass

    if not li.living_sqft:
        s = _pick(attrs, FIELD_ALIASES["living_sqft"])
        if s:
            try:
                maybe("living_sqft", float(s))
            except (ValueError, TypeError):
                pass

    if not li.tax_value:
        # Prefer total; fall back to land + improvement sum
        tv = _pick(attrs, FIELD_ALIASES["tax_value"])
        if not tv:
            land = _pick(attrs, FIELD_ALIASES["land_value"]) or 0
            imp = _pick(attrs, FIELD_ALIASES["improvement_value"]) or 0
            try:
                tv = float(_clean_numeric_str(land)) + float(_clean_numeric_str(imp))
            except (ValueError, TypeError):
                tv = None
        if tv:
            try:
                maybe("tax_value", float(_clean_numeric_str(tv)))
            except (ValueError, TypeError):
                pass

    # Owner / mailing → carried in raw for now (we don't have first-class fields)
    owner = _pick(attrs, FIELD_ALIASES["owner_name"])
    mailing = _pick(attrs, FIELD_ALIASES["mailing_addr"])
    # Charleston's county-native layer has NO single mailing field — it's split
    # across MAIL_ST_NO/MAIL_ST_NAME/MAIL_ST_TYPE. _stitch_situs is generic
    # enough to reuse here unchanged (it just needs a component whose name
    # contains "name", which MAIL_ST_NAME satisfies).
    if not mailing and "MAIL_ST_NO" in attrs:
        mailing = _stitch_situs(attrs, ("MAIL_ST_NO", "MAIL_ST_NAME", "MAIL_ST_TYPE"))
    if owner or mailing:
        gis = li.raw.setdefault("gis", {})
        if owner and not gis.get("owner"):
            gis["owner"] = str(owner).strip()
            filled += 1
        if mailing and not gis.get("mailing"):
            gis["mailing"] = str(mailing).strip()
            filled += 1

    # Senior/legal-residence exemption code (Beaufort county-native only, see
    # FIELD_ALIASES["exemption"]). A lead signal, carried the same way owner/
    # mailing are — no first-class Listing field for it yet.
    exemption = _pick(attrs, FIELD_ALIASES["exemption"])
    if exemption is not None:
        gis = li.raw.setdefault("gis", {})
        if "exemption" not in gis:
            gis["exemption"] = str(exemption).strip()
            filled += 1

    # Vacant / absentee / owner-changed cohorts. These are lead SIGNALS, not
    # descriptive attributes, so they're written even when the parcel match was
    # not confident enough for parcel_id — a wrong flag costs an operator one
    # look, a wrong parcel_id corrupts the dedupe key.
    flags = _cohort_flags(attrs)
    if flags:
        gis = li.raw.setdefault("gis", {})
        for k, v in flags.items():
            if k not in gis:
                gis[k] = v
                filled += 1

    # Recorded deed/book/page + last sale info
    deed_b = _pick(attrs, FIELD_ALIASES["deed_book"])
    deed_p = _pick(attrs, FIELD_ALIASES["deed_page"])
    if not deed_b and not deed_p:
        # Georgetown (LegalReference) / Charleston (DEED_BOOK_PAGE) publish
        # book+page as one combined "book-page" field instead of two columns.
        combined = _pick(attrs, FIELD_ALIASES["deed_combined"])
        if combined:
            deed_b, deed_p = _split_combined_deed(str(combined))
    sale_d = _pick(attrs, FIELD_ALIASES["sale_date"])
    sale_a = _pick(attrs, FIELD_ALIASES["sale_amount"])
    if deed_b or deed_p or sale_d or sale_a:
        gis = li.raw.setdefault("gis", {})
        gis.setdefault("last_sale", {})
        if deed_b:
            gis["last_sale"]["book"] = str(deed_b)
        if deed_p:
            gis["last_sale"]["page"] = str(deed_p)
        if sale_d:
            gis["last_sale"]["date"] = str(sale_d)
        if sale_a:
            try:
                # Some SC layers store the amount as a formatted string with
                # thousands separators / a currency symbol (e.g. Laurens
                # Considerat = '80,000'); strip those before float().
                if isinstance(sale_a, str):
                    sale_a = re.sub(r"[^\d.\-]", "", sale_a)
                if sale_a not in ("", "-", "."):
                    amt = float(sale_a)
                    # Reject corrupted GIS values (e.g. Spartanburg's
                    # uninitialized-double junk in the ~$1.07B-$1.27B band)
                    # so they never reach the published dashboard.
                    if 0 < amt <= _MAX_PLAUSIBLE_SALE:
                        gis["last_sale"]["amount"] = amt
            except (ValueError, TypeError):
                pass

    return filled


# ---- Public API ------------------------------------------------------------------

async def enrich(listings: list[Listing], concurrency: int = 8) -> list[Listing]:
    """Fill missing fields on each listing by hitting the appropriate county GIS REST.

    Pure HTTP, free, fast. Handles SC via SCDOT shared service + NC per-county.
    """
    sem = asyncio.Semaphore(concurrency)
    counts = {"queried": 0, "matched": 0, "fields_filled": 0}

    async def one(c: httpx.AsyncClient, li: Listing,
                  c_mont: httpx.AsyncClient | None = None) -> None:
        if not (li.street_address and li.county and li.state):
            return
        # TAX_SALE_OVERAGE: street_address here is the parcel the claimant
        # LOST at tax sale -- a live GIS query on it resolves whoever owns it
        # NOW, a different person, and would silently attach that stranger's
        # mailing address under the claimant's name.
        if li.listing_type == ListingType.TAX_SALE_OVERAGE:
            return
        # PARCEL-CACHE fast path — this phase's dominant cost is one live address query
        # PER LEAD across ~48k address-having leads (it ran ~6.8h uncapped on 2026-08-14).
        # When a lead already carries a parcel_id in a bulk-cached county, fill owner/value/
        # sqft/acre from the local table and skip the network entirely. Only short-circuits
        # when owner or value is still missing (else fall through to refresh minor fields) --
        # OR when owner_name is present but STALE (see owner_freshness.py / 2026-10-02/03
        # validation: live-confirmed 25.4% of a Buncombe tax-delinquency sample show a
        # DIFFERENT current owner than the board for the identical parcel_id, because this
        # exact "if not li.owner_name" gate never re-checked an already-set value against a
        # since-refreshed cache snapshot sitting right next to it). owner_refresh_due is
        # deliberately gated on li.parcel_id (a free, local recheck) -- it must NOT be true
        # for a lead without one, or it would fall through to the live query below for
        # staleness alone and reintroduce the exact multi-hour cost this fast path exists to
        # avoid.
        owner_refresh_due = bool(li.parcel_id) and bool(li.owner_name) and \
            owner_freshness.is_owner_refreshable(li)
        if li.parcel_id and (not (li.owner_name and li.market_value) or owner_refresh_due):
            try:
                from .parcel_cache import lookup as _pc_lookup
                pcr = _pc_lookup(li.county or "", li.parcel_id, li.state)
            except Exception:  # noqa: BLE001 — cache is best-effort; never break the phase
                pcr = None
            if pcr:
                owner_cand = pcr.get("owner")
                if owner_cand and owner_freshness.should_refresh_owner_name(li, owner_cand):
                    owner_freshness.stamp_owner_name(li, owner_cand)
                # Mirror into raw["gis"]["owner"] like the live-query path already does
                # (line ~1424) -- gap_matrix's atty_taxpayer_of_record scorer requires this
                # exact key for a non-tax_lien/tax_sale row; a cache-filled owner_name alone
                # is invisible to it (audit 2026-10-16, same fix as enrichment_gis_attrs.py).
                if owner_cand:
                    if not isinstance(li.raw, dict):
                        li.raw = {}
                    g = li.raw.setdefault("gis", {})
                    if not g.get("owner"):
                        g["owner"] = str(owner_cand).strip()
                if not li.market_value and pcr.get("market_value"):
                    li.market_value = pcr["market_value"]
                if not li.tax_value and pcr.get("tax_value"):
                    li.tax_value = pcr["tax_value"]
                if not li.living_sqft and pcr.get("living_sqft"):
                    li.living_sqft = pcr["living_sqft"]
                if not li.acreage and pcr.get("acreage"):
                    li.acreage = pcr["acreage"]
                # enrichment_deed_chain.py's own docstring counts gis.last_sale as its single
                # biggest input (46.1%) -- but this fast path never wrote it, only the live
                # query below does (_apply_attrs's own last_sale block), so every cache HIT
                # (the common case for an established county) silently skipped it. The cache
                # already carries sale_price/sale_date (parcel_cache.lookup's own schema; no
                # book/page there, unlike the live query) at zero extra cost -- found 2026-10-16
                # while tracing why deed_chain's measured 17.8% board coverage ran well under
                # the documented 46.1%. Same amount sanity guard _apply_attrs' live path uses.
                if not isinstance(li.raw, dict):
                    li.raw = {}
                gis_cache = li.raw.setdefault("gis", {})
                if not gis_cache.get("last_sale"):
                    last_sale: dict[str, Any] = {}
                    sale_date = pcr.get("sale_date")
                    if sale_date:
                        last_sale["date"] = str(sale_date)
                    try:
                        amt = float(pcr.get("sale_price") or 0)
                    except (TypeError, ValueError):
                        amt = 0.0
                    if 0 < amt <= _MAX_PLAUSIBLE_SALE:
                        last_sale["amount"] = amt
                    if last_sale:
                        gis_cache["last_sale"] = last_sale
                counts["cache_hit"] = counts.get("cache_hit", 0) + 1
                # see _missing_cohort_flags: the cache has no vacant/absentee/owner_changed
                # column, so a county where _cohort_flags actually works gets one live
                # catch-up query instead of returning here -- a one-time cost, not a standing
                # one (the gate flips False once this row's flags are stamped).
                if not (_missing_cohort_flags(li) or _missing_cama_detail(li)):
                    return
            elif owner_refresh_due and li.market_value:
                # Entered ONLY for a stale-owner recheck (owner+value both already
                # present; a real cache MISS otherwise would have `pcr` falsy here too,
                # but there is nothing more this phase needs for this lead) -- bail
                # without falling through to the live query below. A local cache miss
                # is not grounds to pay for a live network re-query just to re-verify
                # an owner name; this lead's owner gets another free chance to refresh
                # whenever its county's parcel_cache next carries a row for it.
                if not (_missing_cohort_flags(li) or _missing_cama_detail(li)):
                    return
        # Normalize county: strip "County", trailing ", NC" or ", SC", whitespace
        county_clean = li.county.replace(" County", "").strip()
        for suffix in (", NC", ", SC", ",NC", ",SC"):
            if county_clean.upper().endswith(suffix):
                county_clean = county_clean[: -len(suffix)].strip()
        county_clean = county_clean.split(",")[0].strip()

        # Extract house number for tighter match
        m = re.match(r"^\s*(\d+)", li.street_address)
        house_no = m.group(1) if m else None

        # GeoServer WFS counties (Dare) use a different query path entirely.
        wfs_cfg = NC_WFS.get(county_clean) if li.state == "NC" else None
        if wfs_cfg:
            async with sem:
                counts["queried"] += 1
                results = await _wfs_query(c, wfs_cfg, li.street_address, house_no)
                if not results:
                    return
                matches = _records_at_address(results, li.street_address, li.city, li.zip_code,
                                              wfs_cfg.get("addr_field"))
                if not matches or not _one_parcel(matches):
                    counts["address_mismatch"] = counts.get("address_mismatch", 0) + 1
                    return
                counts["matched"] += 1
                best, confident = matches[0], True
                best["_match_confident"] = confident
                counts["fields_filled"] += _apply_attrs(li, best)
            return

        out_fields = "*"
        if li.state == "SC":
            # SCDOT SC_Parcels is token-walled (2026-08-12); resolve against the
            # county-native SC_GIS endpoints instead. Same {url, addr_field} shape
            # as NC_GIS: addr_field=None auto-detects situs, a pinned string is the
            # situs column to LIKE-match (Beaufort's GisFile_-prefixed layer).
            cfg = SC_GIS.get(county_clean)
            if not cfg:
                return
            base = cfg["url"]
            out_fields = cfg.get("out_fields") or "*"
            addr_field = cfg.get("addr_field")  # None -> auto-detect
        elif li.state == "NC":
            cfg = NC_GIS.get(county_clean)
            if not cfg:
                return
            base = cfg["url"]
            out_fields = cfg.get("out_fields") or "*"
            cfg_addr = cfg.get("addr_field")
            if isinstance(cfg_addr, str) and cfg_addr.startswith("__concat:"):
                # Concat sentinel — auto-detect can't reconstruct it.
                addr_field = cfg_addr
            elif cfg_addr is None:
                # addr_field=None is the documented "this layer has NO situs
                # column" marker. It used to fall through to _detect_addr_field
                # anyway, which is how Transylvania ended up LIKE-matching the
                # property street against ADDRESS_1 — a field that holds the
                # SECOND OWNER'S NAME on that layer. There is nothing correct to
                # match on here, and a bad match writes a wrong parcel_id into
                # the dedupe key, so skip the county's address path entirely.
                #
                # 2026-08-18: fall back to NC OneMap statewide parcel service
                # for situs. OneMap exposes siteadd (situs) for all 100 NC
                # counties — counties like Rutherford, Transylvania, and New
                # Hanover whose own ArcGIS layer has no situs column can still
                # resolve a street address via OneMap's parcel match.
                if li.street_address and li.parcel_id:
                    onemap_url = (
                        "https://services.nconemap.gov/secure/rest/services/"
                        "NC1Map_Parcels/FeatureServer/1/query"
                    )
                    async with sem:
                        counts["queried"] += 1
                        # Try parcel_id match first (most reliable)
                        pid = li.parcel_id.replace("'", "''")
                        # OneMap requires exact parno match — LIKE queries return 500
                        where = f"parno='{pid}'"
                        params = {
                            "where": where,
                            "outFields": "parno,siteadd,ownname,ownname2,cntyname",
                            "returnGeometry": "true",
                            "outSR": "4326",
                            "resultRecordCount": "5",
                            "f": "json",
                        }
                        try:
                            r = await asyncio.wait_for(
                                c.get(onemap_url, params=params, timeout=20.0), timeout=20.0
                            )
                            if r.status_code == 200:
                                data = r.json()
                                if "error" not in data:
                                    feats = data.get("features", [])
                                    if feats:
                                        attrs = dict(feats[0].get("attributes", {}))
                                        situs = str(attrs.get("siteadd") or "").strip()
                                        if situs:
                                            li.street_address = situs
                                            counts["matched"] += 1
                                            counts["fields_filled"] += 1
                                            return
                        except Exception:
                            pass
                return
            else:
                # Auto-detect (robust against schema drift); the configured
                # string documents what we expect it to land on.
                addr_field = None
        else:
            return

        async with sem:
            counts["queried"] += 1
            results = await _arcgis_query(_client_for(base, c, c_mont), base, addr_field,
                                          li.street_address, house_no, out_fields=out_fields)
            if not results:
                return
            # Only a record whose own situs is this row's house number and street. Two
            # different parcels at that address (two towns) are not told apart: nothing is
            # written from either.
            matches = _records_at_address(results, li.street_address, li.city, li.zip_code,
                                          addr_field)
            if not matches or not _one_parcel(matches):
                counts["address_mismatch"] = counts.get("address_mismatch", 0) + 1
                return
            counts["matched"] += 1
            best, confident = matches[0], True
            # Stash confidence on the chosen result so _apply_attrs can be picky
            # about which fields to write. Specifically: parcel_id only when
            # confident, since a wrong parcel_id corrupts the dedupe key.
            best["_match_confident"] = confident
            counts["fields_filled"] += _apply_attrs(li, best)
            if county_clean in _CAMA_DETAIL_COUNTIES:
                # One-time catch-up done (see _missing_cama_detail) -- stamped even
                # when this specific parcel turns out CAMA-sparse (e.g. a vacant lot;
                # confirmed live some Montgomery parcels are), so it is never
                # re-queried every run just because beds/baths/sqft stayed empty.
                li.raw.setdefault("gis", {})["cama_detail_checked"] = True

    async with client(timeout=20.0) as c, \
            httpx.AsyncClient(timeout=20.0, verify=_montgomery_ssl_context()) as c_mont:
        await asyncio.gather(*(one(c, li, c_mont) for li in listings))

    log.info("enrichment.gis.done", **counts)
    return listings
