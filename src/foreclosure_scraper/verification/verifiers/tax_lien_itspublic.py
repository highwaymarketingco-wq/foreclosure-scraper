"""tax_lien, NC counties whose tax bills are on the BT / ITS "ITSPublic" tax-bill portal: is there a
real delinquent property-tax balance on this parcel?

A tax_lien adapter beside tax_lien_buncombe (the reference), tax_lien_ptscloud and
tax_lien_qpaybill: same SIGNAL, same GOVERNS, same verdict meanings, one tax_lien ledger.

WHY IT EXISTS (2026-10-08). The board's "tax delinquent 2+ years and $500 or more" flag was checked
on 0 of 372 Onslow rows and 0 of 197 Graham rows: no verifier knew these counties' tax site. Both
publish their bills through the same vendor application, which the roll scraper
(scrapers/counties_nc/nc_its_public_tax.py) already reads for the unpaid list. No login, no
CAPTCHA, no terms click-through; the search page only sets an ASP.NET session cookie.

    Onslow   https://tax.onslowcountync.gov/ITSPublicON/TaxBillSearch
    Graham   https://www.bttaxpayerportal.com/ITSPublicGR2.0/TaxBillSearch

NOT covered: Gates (bttaxpayerportal.com/ITSPublicGT, an older 1.0.1 build): every search
(parcel, bill number, a common surname) answered zero records on 2026-10-08, so it cannot decide
anything. Other ITSPublic counties (Person, ...) are one PORTALS entry each once their search is
checked live.

ADDED 2026-10-18 (tax-claim-has-checker's residual counties beyond the original 5). Jones (668
rows) and Caswell (482 rows) are the same ITSPublic 2.0 build (base URLs already live-verified by
the roll scraper, scrapers/counties_nc/nc_its_public_tax.py's own PORTALS):

    Jones    https://www.bttaxpayerportal.com/ITSPublicJN2.0/TaxBillSearch
    Caswell  https://www.bttaxpayerportal.com/ITSPublicCS/TaxBillSearch

Jones' board parcel_id searches directly (ParcelNumber, confirmed against 3 real parcels). Caswell
carries no parcel at all on its own roll block (its rolls' own `parcel` field reads None on every
sampled row) -- `searches()`'s existing roll_account fallback already covers this (confirmed live:
AccountNumber with the roll block's own account value returns real bills). Neither needed a Portal
field beyond the county name and base URL; `ITS_ROLL`'s defaults (parcel_keys/account_key) already
fit.

Person (593 rows) is the SAME Gates-style dead-field case: OwnerLastName search returns real,
correct bills (confirmed live, e.g. account 78159301 / "A1 RENOVATION PROPERTIES, LLC", a real
unpaid 2026 balance), but its own AccountNumber field AND its own roll block's parcel field
(confirmed: "A6948", "1451") both answer zero records for the exact same accounts a name search
just found -- a broken field on this specific portal instance, not a wrong value on our end.

SHIPPED LATER THE SAME NIGHT (2026-10-18): the owner-name search path (Portal.name_search,
_split_owner_name, searches(), search_model()). Davidson (3,200 rows, taxsearch.co.davidson.nc.us
-- a DIFFERENT ItsPublic deployment from the bttaxpayerportal.com-hosted counties above, same
vendor application, same AJAX call shape) turned out to need the same extension: direct
ParcelNumber search never works there either (confirmed exhaustively live earlier the same
night, including the exact canonical PIN read from the county's own GIS layer, every plausible
segment split, and a ParcelSearch=true override -- all 0 results), while OwnerLastName/
OwnerFirstName returns real, correct bills (KOWALSKI ANDERIA, parcel 6654-03-428581). A name_search Portal skips the parcel/account
fields entirely (they are confirmed dead, not merely untried) and searches OwnerLastName/
OwnerFirstName instead, as a last resort only when the row carries a parcel number of its own
(row_parcel_ids' `own`) to bind the result to -- verify()'s existing AccountNumber safety rule
(`want`, never counting the searched value itself as a match) extends unchanged to OwnerName.
address_search is set False for both Davidson and Person: FormattedPropertyAddress was never
tested on either portal, so the no-parcel-at-all and parcel-names-another-address fallback paths
stay on their conservative, own-parcel-only branches rather than trying an unconfirmed field.

ADDED 2026-10-09 (audit tax_checkers_2; same verdict rules, nothing changes for Onslow / Graham):
    Transylvania  https://tax.transylvaniacounty.org/TaxBillSearch     board parcel = ParcelNumber
    Catawba       https://taxbill.catawbacountync.gov/ITSPublicCT       board PIN = AlternateParcelIdentifier
Both run a newer build that answers an EMPTY partial (and the table HTTP 500) unless the posted
model carries every .search-value field of the form (Portal.full_model; the table post then also
sends PostData). Transylvania prints a map reference between the parcel and the situs
("T452 00068A 01 MS.00": Portal.map_ref), its board rows carry 8511-59-1029-000 or the 13-digit
form (Portal.parcel_alnum) and its own roll block raw.transylvania_tax (parcel, account_number;
"Escrow :" where a business bill has no parcel: a placeholder). Catawba has no account search,
prints the PIN with a 0000 pad (3741171043520000 is PIN 374117104352: Portal.pin_pad), no acreage
on bills before levy 2025 (Portal.real_without_units: a bill naming a parcel that is not
"Personal Property"), and its advertisement PDF's id (raw.nc_county_pdf_delinquent_tax.county_id,
4,994 of 5,245 Catawba claim rows have no parcel_id) is the REID/LRK, zero-padded to 7 digits in
the ParcelNumber field (Roll.pad). A county roll's numbers are the row's own only on the roll's own
row (Roll.slug). Brunswick (https://tax.brunsco.net/ITSNet, the older ITSNet build, same calls,
table "TaxBillSearch") orders the grid cells differently and prints the situs in its own cell with
the zip and the taxing jurisdiction after it (Portal.cells = ITSNET_CELLS); the board parcel
(201LA022) is its ParcelNumber; bills of 2012 and earlier carry no description and are not read.
A roll row with no parcel whose account answers only Personal Property bills is
unconfirmed, reason personal_property_only (Transylvania's roll lists business personal property
with parcel "Escrow :" on 163 board rows: not a real-property claim).

THE CALLS (read from the portal's own scripts, live-verified 2026-10-08; form-encoded posts bind
like the page's JSON posts):
    GET  {base}/TaxBillSearch                                  -> ASP.NET_SessionId cookie
    POST {base}/TaxBillSearch/GetSearchTablePartial/  {PageSize, <field>: <value>,
         UnpaidBillsOnly: false}                              -> HTML; stores the search in the
                                                                 session and names its table
                                                                 (PopulateTable("PayTaxBills", ...))
    POST {base}/TaxBillSearch/GetSearchTableData  {Page, NumRows, Table}
         -> {"total", "numRecords", "rows": [{"id": "2025/1278", "cell": [year, bill, account,
            owner, description html, original levy, balance, action html]}]}  every year, paid
            ones with balance 0.00
    POST {base}/TaxBillSearch/ViewTaxBill  {taxYear, billNumber}
         -> HTML: "Current Balance", "Last Payment Date", "Parcel Id", "Alternate Parcel ID#" ...
The description cell is <br>-separated: Onslow "<parcel id> | <map number> | <situs, city, NC,
zip> | 0.840 AC", Graham "<parcel> | <alternate id> | <situs> | 0.280 AC". Real property ends in an
acreage or unit count; a bill without one (personal property, a supplemental bill) is dropped.
The board's Onslow parcel_id is the MAP NUMBER (the portal's Alternate Parcel ID), Graham's is the
parcel number: PORTALS names the search field per county.

VERDICTS (a levy-year Y bill is late once unpaid on January 6 of Y+1, G.S. 105-360;
tax_calendar.delinquent_after):
  confirmed    a real-property bill of a late levy year with a balance today, on the row's own
               parcel (its number exactly, or the parcel that carries the row's address), with the
               owner agreeing or the parcel number exact (the tax_lien_ptscloud v4 rules).
  stale        nothing late is owed, the parcel carries the row's address (or the row has no
               house-numbered address and the parcel number is the row's own), and a claimed year,
               the latest late year, or a bill already late when the board first saw the row was
               paid on or after its delinquency date ("Last Payment Date").
  refuted      as stale, but those bills were paid before their delinquency date.
  unconfirmed  county not configured, no parcel, not found, fetch failure, portal unhealthy, the
               parcel's billing ended before the latest late levy, a bill with no payment date
               (released, adjusted to zero), the parcel's address is another property's and nothing
               ties the row to it (address_parcel_mismatch, address_not_found, ambiguous_account,
               roll_block_unbound), the bills' owner differs and the number is not exact.

WHICH PARCEL, AND THE OWNER (the tax_lien_ptscloud v4 / _tax_common rules, one to one). A parcel is
the row's when its number is one the ROW carries (the board parcel_id; the roll block's parcel and
alternate id on the roll's own row) or when its CURRENT situs (the newest tax year's bills) carries
the row's address. An exact number binds `confirmed` whatever address the county printed; stale and
refuted always need the address (or a row with no house-numbered address and the row's own
number). When the parcel names another address, the address is searched (FormattedPropertyAddress,
house number and street name): exactly one other parcel carrying it is followed only with proof the
row's parcel is wrong (_tax_common.account_choice), else ambiguous_account. A differing or partial
owner on the late bills / the latest bill is unconfirmed unless the parcel number is exact.

TWO CLAIMS (_tax_common, TWO CLAIMS). When nothing late is owed, the paid bills of the decision
years and the history from levy 2019 (at most MAX_HISTORY_VIEWS bill views) are read; evidence
records late_levy_years and chronic_claim, and governs_for keeps tax_lien_chronic when the history
confirms it or could not be read in full.

ADDED 2026-11-16 (gap_matrix follow-up to round 2's rollback_exposure decline, same session, same
day): Scotland and Carteret.
    Scotland's own native bare-digit parcel_id shape (a 6-digit map plus a space plus a variable-
    length lot, "010044 02007") needed the SAME fix class as Duplin/Harnett -- see
    Portal.native_map6_space's own docstring for the live evidence.
    Carteret was wrongly declared "not in PORTALS at all" earlier the SAME day (commit 5469b46e,
    going by nc_its_public_tax.py's own UNREADABLE_PORTALS dict, which never actually names
    Carteret) -- its TaxBillSearch is live, full_model, ITSNET_CELLS, 4,605 real unpaid 2025
    bills; wired in alongside Alleghany/Scotland/Brunswick. Its rollback_exposure is still
    declined (same vendor-wide no-value-split finding as the other 7 counties on this build).

Evidence is a whitelist (public ledger): no owner names, no account numbers, no mailing addresses.

FETCHING. One cookie session per portal per run (reopened after SESSION_MAX_AGE_S), one request at
a time (the sweep's Fetcher paces each host), every search and bill view cached for the run; a
portal that fails PORTAL_MAX_FAILURES times in a row is skipped for the rest of the run
(unconfirmed portal_unhealthy, never refuted).
"""
from __future__ import annotations

import html as _html
import json
import os
import re
import time
import weakref
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Optional

from ... import tax_calendar
from ... import payment_history as ph
from ..core import VerificationResult, result
from . import _tax_common as tc

SIGNAL = "tax_lien"
VERSION = "v1"
TTL_DAYS = 30
RETRY_DAYS = 7
SOURCE = "itspublic"
GOVERNS = tc.GOVERNS          # tax_lien:property_tax, tax_sale:property_tax, ... (_tax_common)
governs_for = tc.governs_for  # per record: a confirmed chronic claim keeps tax_lien_chronic
ROW_SUMMARY_EXCLUDE = ("owner_name",)
#: unconfirmed reasons about the portal's health at check time, not the row (registry, optional)
TRANSIENT_REASONS = ("fetch_failed", "portal_unhealthy", "unreadable_answer",
                     "address_search_failed", "address_parcel_fetch_failed")


ROLL_KEY = "nc_its_public_tax"
ROLL_SLUG = "counties_nc.nc_its_public_tax"


@dataclass(frozen=True)
class Roll:
    """A county roll whose block a board row may carry (raw[key]) and how its numbers search the
    portal. Its numbers are the row's own (exact) only on the roll's OWN row (source == slug): a
    block merged into another source's row is a claim about the block's parcel, not the row's."""
    key: str                                   # raw block key
    slug: str                                  # the roll's own board source
    parcel_keys: tuple[str, ...] = ("parcel", "alternate_id")   # block fields naming the parcel
    search_keys: tuple[str, ...] = ("parcel",)  # those of them searched, in order
    parcel_field: Optional[str] = None         # search field for them (None: the portal's)
    pad: int = 0                               # zero-pad an all-digit block parcel to this width
    account_key: Optional[str] = "account"     # block field naming the taxpayer account


#: the ITSPublic roll scraper's own block (Onslow, Graham)
ITS_ROLL = Roll(ROLL_KEY, ROLL_SLUG)
#: tax_lien_itspublic v1 (2026-10-09): Transylvania's own roll scraper reads the same vendor
TRANSYLVANIA_ROLL = Roll("transylvania_tax", "counties_nc.transylvania_delinquent_tax",
                         parcel_keys=("parcel",), search_keys=("parcel",),
                         account_key="account_number")
#: Catawba's advertisement PDF: its id is the REID/LRK (the portal's ParcelNumber, 7 digits
#: zero-padded: PDF 27012 -> 0027012, live 2026-10-09), not an account number
CATAWBA_PDF_ROLL = Roll("nc_county_pdf_delinquent_tax", "counties_nc.nc_county_pdf_delinquent_tax",
                        parcel_keys=("county_id",), search_keys=("county_id",),
                        parcel_field="ParcelNumber", pad=7, account_key=None)


@dataclass(frozen=True)
class Portal:
    county: str
    base: str                      # .../ITSPublicXX, no trailing slash
    parcel_field: str              # the search field that takes the BOARD's parcel id
    address_search: bool = True    # the form offers FormattedPropertyAddress
    #: place names that end a situs line ("105 FOX LN HUBERT NC 28539"), longest first
    cities: tuple[str, ...] = ()
    rolls: tuple[Roll, ...] = (ITS_ROLL,)
    #: the build needs every .search-value field in the posted model, else the partial answers an
    #: empty body and the table HTTP 500 (Transylvania, Catawba; live 2026-10-09)
    full_model: bool = False
    #: extra .search-value fields of that model (Catawba: AlternateParcelIdentifier)
    model_fields: tuple[str, ...] = ()
    account_search: bool = True    # the form offers AccountNumber
    #: a bill whose description has no acreage is still real property when it names a parcel and
    #: is not "Personal Property" (Catawba prints no acreage on bills before levy 2025)
    real_without_units: bool = False
    #: a description part that is a map reference, not the situs (Transylvania prints
    #: "T452 00068A 01 MS.00" between the parcel and the situs)
    map_ref: Optional[str] = None
    #: the bill's parcel id is the board's PIN plus this zero pad (Catawba: 3741171043520000 is
    #: PIN 374117104352): the unpadded form is added to the bill's ids
    pin_pad: str = ""
    #: search the board parcel as [0-9A-Z] only (Transylvania boards carry 8511-59-1029-000)
    parcel_alnum: bool = False
    #: the grid's cell order (CELLS; ITSNET_CELLS for the older ITSNet build)
    cells: tuple = (0, 1, 3, 4, 5, 6, 7, None)
    #: this portal's own parcel/account fields answer zero to every value we have (Davidson,
    #: Person: live-confirmed broken, not a wrong value on our end) -- skip them entirely and
    #: search OwnerLastName/OwnerFirstName instead, binding the result with the row's own known
    #: parcel numbers (searches(), verify()'s `want` rule already does this for AccountNumber)
    name_search: bool = False
    #: the board's parcel_id sometimes arrives as this portal's own native map-lot number with
    #: the connecting dash stripped out (Duplin: a bare '111401' for its native 'MM-LLLL--' id,
    #: e.g. '11-1401--') -- root-caused and confirmed live 2026-11-15 against the real portal for
    #: every example failing id in feedback_duplin_harnett_parcel_id_format_mismatch_2026-10-31.md
    #: ('111401'->'11-1401--' 8 bills/CHASTEN EVELYN A, '07862'->'07-862--' 15 bills/DAVIS MILTON
    #: & OTHERS, '072369'->'07-2369--' 15 bills, '13761'->'13-761--' 15 bills/DAVIS RUDOLPH,
    #: '072778'->'07-2778--' 15 bills/DAVIS RUFFIN MARK; searching the bare digits, or the dash
    #: with no trailing pad, answers zero every time -- only the full padded form resolves). The
    #: bare digits are this SAME number, dash removed, almost certainly from this project's other
    #: Duplin producer (counties_nc.nc_civicplus_tax_sale's "Parcel ID#<digits>" prose extraction
    #: off the county's own tax-foreclosure notices) rather than this module's own roll scraper
    #: (which already keeps the dash, parse_description_cols()). See _native_map_lot() (searches())
    #: and parse_description()'s id loop below, which tolerates this same portal's own
    #: embedded-space rendering of that id ('11-1401-  -', '09- 747-  -') so a bill found under
    #: the reformatted search is still recognized as carrying the row's own known parcel number
    #: (both ends of this flag are needed together; reformatting the search alone finds the right
    #: bill but parse_description would still fail to bind it, and vice versa). Does not touch
    #: the 12-digit GIS PIN most Duplin board rows actually carry (a different id NAMESPACE for
    #: the same parcel, not a formatting variant of this one -- confirmed by
    #: enrichment_duplin_rollback_exposure.py's own live-matched pair, parcel_id 247514330584 =
    #: tenant parcel '01-1919- -': no digit-substring or pad/unpad relationship between them, so
    #: there is no safe transform for that format here) or the rare rows that already carry the
    #: correct dashed form -- both pass through _native_map_lot() unchanged (5-6 bare digits only,
    #: the evidenced shape; not generalized beyond it).
    native_map_lot_dash: bool = False
    #: same bug CLASS as native_map_lot_dash, different vendor instance and different native
    #: punctuation (Harnett, cama.harnett.org/ITSPublicHT: a SPACE-segmented map-block[-lot] id,
    #: not a dash one) -- root-caused and confirmed live 2026-11-15, see
    #: feedback_duplin_harnett_parcel_id_format_mismatch_2026-10-31.md's own Harnett half.
    #: counties_nc/nc_its_public_tax.py's OWN roll scraper (parse_description_cols()) strips ALL
    #: internal whitespace from this portal's native id before it ever reaches the board --
    #: EVERY one of Harnett's 1,343 nc_its_public_tax board rows (full board scan, zero
    #: exceptions) is a bare digit run of exactly 10, 12, 14 or 16 digits. Live-verified for 8
    #: real board rows, 2026-11-15: cross-checked each one's TRUE native id against the SAME
    #: host's BasicSearch/ViewParcel product (enrichment_harnett_rollback_exposure.py's own
    #: owner+address match, e.g. '0995580013' is really '099558    0013', '010505000801' is
    #: really '010505    0008 01') -- the bare digits alone answer zero live on TaxBillSearch
    #: for all 8 (confirmed), the reformatted id answers the row's own real, correctly-owned,
    #: correctly-sitused bills for all 8 (also confirmed, address and owner both checked, plus a
    #: '999999    9999' negative control answering zero to rule out an unfiltered default list).
    #: See _native_map_lot_space() (searches()) and parse_description()'s id loop, which -- like
    #: native_map_lot_dash's own embedded-space tolerance -- recognizes this portal's own
    #: space-padded id token in a found bill's description so the match still binds (both ends
    #: needed together, same reason native_map_lot_dash needs both of its own). Not generalized
    #: beyond the evidenced 10/12/14/16-digit shape.
    native_map_lot_space: bool = False
    #: Scotland's own native MAP-LOT id shape: a fixed 6-digit MAP number, one space, then a
    #: VARIABLE-length LOT/block number (5 digits in nearly every live example; one read 7 --
    #: "030426 0110601" -- so the lot side is not padded to one fixed width, unlike Harnett's
    #: BLOCK). Unlike native_map_lot_space (ambiguous between two readings because Harnett's own
    #: MAP segment length itself varies), Scotland's MAP segment was exactly 6 digits in every
    #: one of 5 different live accounts/parcels sampled 2026-11-16 off TaxBillSearch's own
    #: current Description cells, so a bare digit run has exactly ONE plausible reading. Root-
    #: caused and confirmed live 2026-11-16 (this session's gap_matrix follow-up on
    #: multi_year_delinquent_tax/atty_tax_verified_confirmed, docs/gap_matrix/gap_list_2026-11-
    #: 16.csv): a ledger entry for board parcel '01004402007' (bare, no space) recorded
    #: "parcel_not_found" (checked 2026-11-03/11-05) -- searching that exact bare string live
    #: answers 0 records (reproduced twice), while the reformatted '010044 02007' answers the
    #: row's own real bills (reproduced twice: 2 unpaid bills, owner CROMARTIE JAMES, account
    #: 1010114). Three OTHER Scotland ledger entries whose board parcel ALREADY carried the
    #: native space ('010041 01020', '030402 03004', '010205 01003') all answer their own real
    #: bills live today despite having recorded "parcel_not_found" too on their first (and only)
    #: check -- a transient portal/session hiccup at check time, not a format bug; TTL_DAYS/
    #: RETRY_DAYS already re-checks those on the normal cadence, so only the bare-digit SHAPE
    #: itself (this flag) needed a code fix. See _native_map6_space() (searches()) and
    #: parse_description()'s id loop, which -- like native_map_lot_dash's and
    #: native_map_lot_space's own tolerance -- recognizes this portal's own single-space id
    #: token in a found bill's description so the match still binds (both ends needed together).
    native_map6_space: bool = False


PORTALS: dict[str, Portal] = {
    "Onslow": Portal(
        "Onslow", "https://tax.onslowcountync.gov/ITSPublicON", "AlternateParcelIdentifier",
        cities=("NORTH TOPSAIL BEACH", "TOPSAIL BEACH", "SNEADS FERRY", "HOLLY RIDGE",
                "MIDWAY PARK", "PINEY GREEN", "MAPLE HILL", "CAMP LEJEUNE", "STUMP SOUND",
                "SURF CITY", "JACKSONVILLE", "SWANSBORO", "RICHLANDS", "MAYSVILLE", "HAMPSTEAD",
                "POLLOCKSVILLE", "WILMINGTON", "BELGRADE", "FOLKSTONE", "VERONA", "HUBERT",
                "COMFORT", "TAR HEEL")),
    "Graham": Portal("Graham", "https://www.bttaxpayerportal.com/ITSPublicGR2.0", "ParcelNumber"),
    "Jones": Portal("Jones", "https://www.bttaxpayerportal.com/ITSPublicJN2.0", "ParcelNumber"),
    "Caswell": Portal("Caswell", "https://www.bttaxpayerportal.com/ITSPublicCS", "ParcelNumber"),
    #: Davidson and Person: own ParcelNumber/AccountNumber/roll-parcel fields all answer zero to
    #: every value tried (confirmed live, incl. Davidson's own GIS-sourced canonical PIN) -- the
    #: field is set for Portal's sake but name_search routes every search to OwnerLastName/
    #: OwnerFirstName instead (see Portal.name_search, searches(), the module docstring)
    #: address_search=False: FormattedPropertyAddress is untested on this portal (only
    #: OwnerLastName/OwnerFirstName were live-verified) -- False keeps verify()'s own
    #: no-parcel-at-all fallback (_by_address) from trying an unconfirmed field, and keeps
    #: _bind()'s address-mismatch path on its conservative, own-parcel-only branch
    "Davidson": Portal("Davidson", "https://taxsearch.co.davidson.nc.us", "ParcelNumber",
                       address_search=False, name_search=True),
    #: full_model=True per the roll scraper's own confirmed config (nc_its_public_tax.ITSPortal
    #: "Person": an empty partial 500s here same as Transylvania/Catawba); address_search=False
    #: for the same untested-field reason as Davidson above
    "Person": Portal("Person", "https://www.bttaxpayerportal.com/ITSPublicPR", "ParcelNumber",
                     full_model=True, address_search=False, name_search=True),
    #: ADDED 2026-11-17 (gap_matrix round 20, atty_tax_verified_confirmed's own primary target).
    #: Moore was already in nc_its_public_tax.py's own PORTALS (ITSPublicMO, the SAME host as
    #: Person minus the ".com" -- "https://bttaxpayerportal.com/ITSPublicMO", no "www.") with
    #: zero verifier coverage. Live-confirmed 2026-11-17, the SAME dead-ParcelNumber /
    #: working-OwnerName split as Davidson/Person: ParcelNumber with the board's own 12-digit
    #: GIS PIN as-is ("855212865690") answers 0 records, while OwnerLastName/OwnerFirstName
    #: (full_model, the Person shape -- an empty partial also 500s here) returns real bills --
    #: confirmed on 3 of 3 real board rows, each one's own exact 12-digit parcel_id appearing
    #: among the owner's returned bills: "RESORTS OF PINEHURST INC" (151 bills, 2 carry
    #: 855212865690, $386,490.50 2026 original, Paid); "BROWN FAMILY BUILDERS, LLC" (1 bill,
    #: carries 953302793031 exactly, Paid); "WRIGHT"/"MARILYN" (16 bills across 2 Wright
    #: taxpayers, 2 of them -- 2026 and 2025 -- carry 858406488091 exactly, Paid). The grid's
    #: own cell order is the module's DEFAULT CELLS (year, bill, account, owner, description,
    #: levy, balance, action -- an 8-cell row, situs embedded in the description, confirmed by
    #: the live sample rows above), NOT the separate-Address ITSNET_CELLS layout Carteret/
    #: Alleghany/Scotland/Brunswick use -- no `cells=` override needed. address_search=False
    #: for the same untested-field reason as Davidson/Person (FormattedPropertyAddress was never
    #: tried live). Moore's board rows here are from `counties_generic.liensnc`, not this
    #: county's own roll (nc_its_public_tax writes Moore's roll block under a DIFFERENT source,
    #: so `_own_roll()` never matches) -- same as Davidson, no `rolls=` override needed either.
    "Moore": Portal("Moore", "https://bttaxpayerportal.com/ITSPublicMO", "ParcelNumber",
                    full_model=True, address_search=False, name_search=True),
    "Transylvania": Portal(
        "Transylvania", "https://tax.transylvaniacounty.org", "ParcelNumber",
        rolls=(ITS_ROLL, TRANSYLVANIA_ROLL), full_model=True, map_ref=r"\bMS\.\d+$",
        parcel_alnum=True),
    "Brunswick": Portal(
        "Brunswick", "https://tax.brunsco.net/ITSNet", "ParcelNumber",
        cities=("BOILING SPRING LAKES", "OCEAN ISLE BEACH", "BALD HEAD ISLAND", "CAROLINA SHORES",
                "HOLDEN BEACH", "CASWELL BEACH", "SUNSET BEACH", "OAK ISLAND", "VARNAMTOWN",
                "SANDY CREEK", "WILMINGTON", "SOUTHPORT", "SHALLOTTE", "NORTHWEST", "WINNABOW",
                "CALABASH", "LONGWOOD", "BELVILLE", "ST JAMES", "BOLIVIA", "LELAND", "NAVASSA",
                "SUPPLY", "ASH"),
        real_without_units=True, cells=(0, 1, 3, 7, 4, 5, None, 8)),
    "Catawba": Portal(
        "Catawba", "https://taxbill.catawbacountync.gov/ITSPublicCT", "AlternateParcelIdentifier",
        cities=("SHERRILLS FORD", "LONG VIEW", "CLAREMONT", "CONOVER", "HICKORY", "MAIDEN",
                "NEWTON", "CATAWBA", "TERRELL", "VALE"),
        rolls=(ITS_ROLL, CATAWBA_PDF_ROLL), full_model=True,
        model_fields=("AlternateParcelIdentifier",), account_search=False,
        real_without_units=True, pin_pad="0000", parcel_alnum=True),
}
_BY_COUNTY = {k.lower(): v for k, v in PORTALS.items()}
#: a PTS Cloud roll row geocoded into one of these counties is tax_lien_ptscloud's (its claim is
#: about a parcel of the PTS tenant's county)
PTS_ROLL_SLUG = "counties_nc.nc_ptscloud_delinquent_tax"

NUM_ROWS = 100
MAX_PAGES = 2
MAX_SEARCHES = 2
MAX_ADDRESS_CANDIDATES = 3
MAX_BILL_CHECKS = 2
MAX_HISTORY_VIEWS = 8          # bill views for the decision years plus the history, per parcel
PORTAL_MAX_FAILURES = 2
SESSION_MAX_AGE_S = 15 * 60
TIMEOUT_S = 40.0

_NAME = __name__.rsplit(".", 1)[-1]


# ---------------------------------------------------------------------------
# which rows, which portal, which parcel (pure)
# ---------------------------------------------------------------------------

def portal_of(row: Any) -> Optional[Portal]:
    return _BY_COUNTY.get(str(tc.g(row, "county") or "").strip().lower())


def roll_of(row: Any) -> Optional[tuple[Roll, dict]]:
    """(roll, block) of the first of the row's portal's rolls whose block the row carries for the
    row's own county (a block naming no county is taken as the row's)."""
    portal = portal_of(row)
    raw = tc.raw_of(row)
    county = str(tc.g(row, "county") or "").strip().lower()
    for roll in (portal.rolls if portal else (ITS_ROLL,)):
        b = raw.get(roll.key)
        if isinstance(b, dict) and str(b.get("county") or county).strip().lower() == county:
            return roll, b
    return None


def roll_block(row: Any) -> Optional[dict]:
    """The block of the row's county roll (roll_of) when it is for the row's own county."""
    rb = roll_of(row)
    return rb[1] if rb else None


def _own_roll(row: Any) -> Optional[tuple[Roll, dict]]:
    """roll_of(row) when the row IS that roll's row (its numbers are the row's own)."""
    rb = roll_of(row)
    return rb if rb and tc.g(row, "source") == rb[0].slug else None


def applies(row: dict) -> bool:
    # ITSPUBLIC_SKIP_COUNTIES=County1,County2 (2026-10-31): a scoped, reversible escape
    # hatch for a county whose rows are returning real but useless parcel_not_found answers
    # on nearly every candidate (confirmed live: Duplin, sweep #26 of the 2026-10-29
    # tax_lien verification cycle, 18/635 confirmed -- see
    # feedback_duplin_harnett_parcel_id_format_mismatch_2026-10-31.md). Root-caused
    # 2026-11-15: the board carries at least 3 different parcel_id shapes for Duplin -- a
    # 12-digit GIS PIN (a different id NAMESPACE, not fixable here, see
    # Portal.native_map_lot_dash), a rare already-correct dashed legacy form, and a bare
    # 5-6 digit form (almost certainly counties_nc.nc_civicplus_tax_sale's "Parcel ID#"
    # prose extraction off the county's own notices, this portal's own native map-lot
    # number with its dash stripped) -- fixed for that last, evidenced shape
    # (Portal.native_map_lot_dash, _native_map_lot()). Harnett's own share of this same bug
    # class, ALSO root-caused 2026-11-15 (same memory file): unlike Duplin, every one of its
    # 1,343 nc_its_public_tax rows is the SAME shape, a bare 10/12/14/16-digit run of this
    # portal's own native SPACE-segmented map-block[-lot] id with the spaces stripped by the
    # roll scraper itself (Portal.native_map_lot_space, _native_map_lot_space()) -- no
    # unrelated id namespace found on this county, so no skip was ever needed for it. Kept as
    # a general-purpose escape hatch (same pattern as avalon_tax.py's AVALON_TAX_SKIP) for
    # whatever is still unresolved on these or another county. Default (unset) behavior is
    # completely unchanged.
    skip = {c.strip().lower() for c in
            (os.environ.get("ITSPUBLIC_SKIP_COUNTIES") or "").split(",") if c.strip()}
    if skip and str(row.get("county") or "").strip().lower() in skip:
        return False
    if str(row.get("state") or "").strip().upper() != "NC":
        return False
    if portal_of(row) is None or str(row.get("source") or "") == PTS_ROLL_SLUG:
        return False
    return tc.claims_property_tax(row, roll_block(row) is not None)


def _key(p: Any) -> str:
    """alnum identifier of a parcel number, '' for a placeholder (empty, all zeros, no digit at
    all: Transylvania's roll prints "Escrow :" where a business bill has no parcel)."""
    k = tc.alnum(p)
    return "" if not k or set(k) <= {"0"} or not re.search(r"\d", k) else k


#: a bare board parcel_id this short is Duplin's own 'MM-LLLL' map-lot number with the dash
#: removed (Portal.native_map_lot_dash) -- every evidenced example is 5 or 6 digits; a longer
#: run (the 12-digit GIS PIN) or one that already has a dash is left alone (_native_map_lot)
_BARE_DIGIT_PARCEL = re.compile(r"^\d{5,6}$")


def _native_map_lot(pid: str) -> str:
    """pid reformatted into Duplin's own ITSPublicDL ParcelNumber search shape when it is a
    bare 5-6 digit run (Portal.native_map_lot_dash): the first two digits are the map number,
    the rest are the lot, joined by the dash the portal's own numbering always carries, with a
    trailing '--' for its two always-empty block/suffix segments -- '111401' -> '11-1401--'.
    Confirmed live 2026-11-15: the bare digits alone, and a dash with no trailing pad, both
    answer zero records on the real portal; only this exact padded form resolves (see
    Portal.native_map_lot_dash's docstring for the live-verified examples). Anything else
    (the 12-digit PIN, an already-dashed value) is returned unchanged -- a narrow, evidenced
    transform, not a guess at the general case."""
    return f"{pid[:2]}-{pid[2:]}--" if _BARE_DIGIT_PARCEL.match(pid) else pid


#: Harnett's own evidenced bare board parcel_id shape (Portal.native_map_lot_space): the WHOLE
#: nc_its_public_tax roll is one of exactly these 4 lengths, zero exceptions (full board scan,
#: 2026-11-15) -- a run of any other length is left alone (returned unchanged, single-element).
_BARE_DIGIT_PARCEL_HARNETT = re.compile(r"^\d{10}$|^\d{12}$|^\d{14}$|^\d{16}$")


def _native_map_lot_space(pid: str) -> list[str]:
    """pid reformatted into Harnett's own cama.harnett.org/ITSPublicHT ParcelNumber search
    shape(s) (Portal.native_map_lot_space), when it is a bare 10/12/14/16-digit run; otherwise
    [pid] unchanged. The native id is a MAP number left-justified in a 10-character field
    (space-padded on the right when shorter), directly followed by a 4-digit BLOCK number,
    OPTIONALLY followed by one space and a 2-digit LOT/unit number ('130630    0049',
    '010505    0008 01') -- live-verified 2026-11-15 against 8 real board rows, cross-checked
    against the SAME host's BasicSearch/ViewParcel product for each one's true native id (see
    Portal.native_map_lot_space's own docstring for the evidence).

    The MAP number's own length varies (6, 8 or 10 digits in every example seen), so a bare
    digit run alone cannot say whether its own trailing 2 digits are a LOT suffix or the tail of
    BLOCK -- both readings are returned (LOT-present first: 6 of the 8 live examples carried
    one), and verify()'s existing owner/address-bound confirmation (the SAME safety net every
    other candidate in this module already relies on) is what decides which, never a guess
    trusted alone. A wrong reading answers zero live (confirmed on every evidenced length this
    was tried against) or, if it ever did land on a different real parcel, would simply fail
    that bind and fall through to unconfirmed -- the same outcome any other mismatched candidate
    already gets."""
    if not _BARE_DIGIT_PARCEL_HARNETT.match(pid):
        return [pid]
    lot, block6, map6 = pid[-2:], pid[-6:-2], pid[:-6]
    block4, map4 = pid[-4:], pid[:-4]
    return [f"{map6:<10}{block6} {lot}", f"{map4:<10}{block4}"]


#: Scotland's own evidenced bare board parcel_id shape (Portal.native_map6_space): a 6-digit MAP
#: plus at least one LOT digit, 7-20 total (room past the longest live example read, 13 digits) --
#: a run outside this range is left alone (returned unchanged).
_BARE_DIGIT_PARCEL_SCOTLAND = re.compile(r"^\d{7,20}$")


def _native_map6_space(pid: str) -> str:
    """pid reformatted into Scotland's own ITSPublicSC ParcelNumber search shape
    (Portal.native_map6_space) when it is a bare 7-20-digit run: the first 6 digits are the map
    number, the rest is the lot, joined by the single space the portal's own numbering always
    carries -- '01004402007' -> '010044 02007'. Confirmed live 2026-11-16: the bare digits alone
    answer zero records on the real portal (reproduced twice), only this exact single-space form
    resolves (also reproduced twice) -- see Portal.native_map6_space's own docstring for the
    live-verified example. Anything else (already spaced, non-digit, too short/long) is returned
    unchanged -- a narrow, evidenced transform, not a guess at the general case."""
    return f"{pid[:6]} {pid[6:]}" if _BARE_DIGIT_PARCEL_SCOTLAND.match(pid) else pid


def _roll_parcels(roll: Roll, blk: dict, keys: Optional[tuple[str, ...]] = None) -> list[str]:
    out = []
    for f in (roll.parcel_keys if keys is None else keys):
        v = str(blk.get(f) or "").strip()
        if roll.pad and v.isdigit() and len(v) < roll.pad:
            v = v.zfill(roll.pad)
        if _key(v):
            out.append(v)
    return out


def row_parcel_ids(row: Any) -> tuple[frozenset, frozenset]:
    """(own, exact) parcel numbers of the row (tax_lien_ptscloud.row_parcel_ids' rule): the board
    parcel_id, and on the roll's OWN row the block's parcel and alternate id. exact drops the
    numbers a resolver attached (a guess, not corroboration)."""
    own: set[str] = set()
    exact: set[str] = set()
    resolved = tc.parcel_resolved(row)

    def add(num: Any, exact_ok: bool) -> None:
        k = _key(num)
        if k:
            own.add(k)
            if exact_ok:
                exact.add(k)

    add(tc.g(row, "parcel_id"), not resolved)
    rb = _own_roll(row)
    if rb is not None:
        for v in _roll_parcels(*rb):
            add(v, True)
    return frozenset(own), frozenset(exact)


#: a business name goes whole into OwnerLastName with no first name ("A1 RENOVATION PROPERTIES,
#: LLC" found its real unpaid bill submitted exactly this way earlier the same night -- a repeat
#: check right before shipping could not reproduce that one account on Person any more, under
#: this string or several spelling variants, most likely because it was paid/resolved in the
#: hours between; OwnerLastName/OwnerFirstName itself was reconfirmed live and working on Person
#: moments before shipping with a plain individual name, "SMITH", returning thousands of real
#: rows, so the search mechanism is not in question, only whether that one specific account is
#: still live). Only unambiguous legal-entity markers: "ESTATE"/"TRUST"/"TRUSTEE" are
#: deliberately excluded -- Davidson's own live-confirmed individual case "ALSTON JAMES M ESTATE"
#: split successfully as LAST=ALSTON, FIRST=JAMES (the plain two-token split below), and a
#: decedent's estate or a living trust still carries the person's own "LAST FIRST ..." name in
#: these rolls
_BUSINESS_RE = re.compile(
    r"\b(?:LLC|L\.L\.C\.?|PLLC|LLP|LP|L\.P\.?|INC|CORP|CORPORATION|COMPANY|LTD|PA|P\.A\.?|"
    r"HOLDINGS|ENTERPRISES|PROPERTIES|PARTNERS|ASSOCIATES|INVESTMENTS|VENTURES|REALTY|"
    r"CONSTRUCTION|DEVELOPMENT|MANAGEMENT)\b", re.I)


def _split_owner_name(owner: Any) -> tuple[str, str]:
    """(OwnerLastName, OwnerFirstName) for a name_search Portal. The board/roll print an
    individual as "LAST FIRST [MIDDLE...]" with no comma (confirmed live: "KOWALSKI ANDERIA",
    "ALSTON JAMES M ESTATE") or "LAST,FIRST MIDDLE" with one (Davidson roll rows print both); a
    business name has no first name at all. Only the first two tokens are kept -- the exact
    split does not have to be right, because verify()'s `want` rule (searches() below) only ever
    binds a name-search result to a parcel the row already carries; a loose split that still
    lands the right account in the result list is as good as an exact one."""
    name = " ".join(str(owner or "").split()).strip(" ,")
    if not name:
        return "", ""
    if _BUSINESS_RE.search(name):
        return name, ""
    if "," in name:
        last, _, rest = name.partition(",")
        first = rest.split()[0] if rest.split() else ""
        return last.strip(), first
    parts = name.split()
    return parts[0], (parts[1] if len(parts) > 1 else "")


def searches(row: Any, portal: Portal) -> list[tuple[str, str, str]]:
    """[(field, value, where it came from)], best first, distinct.

    A name_search portal's own parcel/account fields are confirmed dead (Portal.name_search):
    skip them and search OwnerLastName/OwnerFirstName instead ("OwnerName", the owner's raw text;
    search_model() does the splitting) -- a last resort, only when the row carries a parcel
    number of its own to bind the result to (row_parcel_ids' `own`; verify()'s `want` rule treats
    "OwnerName" the same as "AccountNumber": the searched text itself never counts as a match).

    Every other portal: the board parcel in the county's board-parcel field, then the roll
    block's parcel, then the block's account (an account holds every parcel of a taxpayer: its
    bills are filtered by the row's numbers)."""
    out: list[tuple[str, str, str]] = []
    if portal.name_search:
        owner = str(tc.g(row, "owner_name") or "").strip()
        own, _exact = row_parcel_ids(row)
        if owner and own:
            out.append(("OwnerName", owner, "owner_name"))
    else:
        pid = str(tc.g(row, "parcel_id") or "").strip()
        if _key(pid):
            if portal.native_map_lot_dash:
                out.append((portal.parcel_field, _native_map_lot(pid), "board_parcel"))
            elif portal.native_map_lot_space:
                # two candidate readings (LOT-present / no-LOT): see
                # _native_map_lot_space()'s own docstring for why one bare digit run cannot
                # say which reading is right -- verify()'s own owner/address bind decides.
                for cand in _native_map_lot_space(pid):
                    out.append((portal.parcel_field, cand, "board_parcel"))
            elif portal.native_map6_space:
                # one reading only: see _native_map6_space()'s own docstring for why
                # Scotland's fixed 6-digit map segment makes the split unambiguous.
                out.append((portal.parcel_field, _native_map6_space(pid), "board_parcel"))
            else:
                out.append((portal.parcel_field, tc.alnum(pid) if portal.parcel_alnum else pid,
                            "board_parcel"))
        rb = _own_roll(row)
        if rb is not None:
            roll, blk = rb
            for p in _roll_parcels(roll, blk, roll.search_keys):
                out.append((roll.parcel_field or portal.parcel_field,
                            tc.alnum(p) if portal.parcel_alnum else p, "roll_block"))
            acct = str(blk.get(roll.account_key) or "").strip() if roll.account_key else ""
            if _key(acct) and portal.account_search:
                out.append(("AccountNumber", acct, "roll_account"))
    # exact-value dedup, not alnum: native_map_lot_space emits two DELIBERATELY different
    # readings of the same bare board value (_native_map_lot_space) that must both survive to
    # be tried -- they share one alnum key (same digits, only the space position differs) but
    # are never the same string. An alnum key still collapsed every PRE-existing case fed here
    # (board_parcel/roll_block always write the identical literal string for the same value),
    # so this is strictly a superset, never fewer entries surviving than before.
    seen, keep = set(), []
    for f, v, src in out:
        k = (f, v)
        if k in seen:
            continue
        seen.add(k)
        keep.append((f, v, src))
    return keep


def claimed_years(row: Any) -> list[int]:
    years = tc.claimed_years_common(row) | tc.source_block_years(row)
    blk = roll_block(row)
    if blk is not None:
        for y in blk.get("years") or []:
            years.add(tc.to_int(y))
    return sorted((y for y in years if 1990 < y < 2100), reverse=True)


# ---------------------------------------------------------------------------
# parsing (pure)
# ---------------------------------------------------------------------------

_TAG = re.compile(r"<[^>]+>")
_BR = re.compile(r"<br\s*/?>", re.I)
_UNITS = re.compile(r"^\d+(?:\.\d+)?\s*(AC|LT|UT|SF|SQFT)$", re.I)
_ID = re.compile(r"^[0-9A-Z][0-9A-Z.\-]*$")
_ZIP = re.compile(r"\s+\d{5}(?:-\d{4})?$")
_STATE = re.compile(r"\s+NC$")
_STREET_SUFFIX = frozenset({"ST", "STREET", "RD", "ROAD", "DR", "DRIVE", "LN", "LANE", "CT", "COURT",
                            "CIR", "CIRCLE", "AVE", "AVENUE", "BLVD", "HWY", "HIGHWAY", "WAY", "TRL",
                            "TRAIL", "PL", "PLACE", "PKWY", "PARKWAY", "LOOP", "TER", "TERRACE", "CV",
                            "COVE", "RUN", "PT", "PIKE", "XING", "SQ", "BND", "PATH", "ROW", "EXT",
                            "ALY", "TRCE", "PASS"})


def _text(cell: Any) -> str:
    return " ".join(_html.unescape(_TAG.sub(" ", str(cell or ""))).split())


def _money(v: Any) -> Optional[float]:
    s = re.sub(r"[^\d.\-]", "", str(v or ""))
    if not s or s in (".", "-"):
        return None
    try:
        return round(float(s), 2)
    except ValueError:
        return None


_PERSONAL = re.compile(r"^personal\s+property\b", re.I)


def parse_description(desc_html: Any, portal: Optional[Portal] = None) -> dict:
    """{"ids": [...], "situs": str | None, "real": bool} from a description cell. The portal's
    quirks (Portal: real_without_units, map_ref, pin_pad) apply when it is given."""
    parts = [_text(p) for p in _BR.split(str(desc_html or ""))]
    parts = [p for p in parts if p]
    units = bool(parts) and bool(_UNITS.match(parts[-1]))
    body = parts[:-1] if units else parts
    map_ref = re.compile(portal.map_ref, re.I) if portal is not None and portal.map_ref else None
    ids: list[str] = []
    situs = None
    for p in body:
        if " " not in p and re.search(r"\d", p) and _ID.match(p.upper()) and len(p) <= 24:
            ids.append(p)
        elif (portal is not None and portal.native_map_lot_dash and "-" in p and len(p) <= 24
              and _ID.match(re.sub(r"\s+", "", p).upper())):
            # this portal pads its own native id with spaces INSIDE the dash-segmented token
            # itself (Duplin: "11-1401-  -", "09- 747-  -") -- still the parcel id, not a
            # situs, once those internal spaces are ignored (Portal.native_map_lot_dash); the
            # "-" in p requirement keeps this from ever matching a real situs line (none in
            # this vendor's data carries a dash) the way blindly space-stripping every token
            # would (a street address stripped of spaces is still a plain alnum run too)
            ids.append(re.sub(r"\s+", "", p))
        elif (portal is not None and portal.native_map_lot_space and " " in p and len(p) <= 24
              and not re.search(r"[A-Za-z]", p) and _ID.match(re.sub(r"\s+", "", p).upper())):
            # Harnett's own native MAP-BLOCK[-LOT] id is printed WITH its real internal padding
            # spaces (Portal.native_map_lot_space, "010505    0008 01") -- still the parcel id,
            # not a situs, once those spaces are ignored. No letters ever appear in this
            # vendor's own digit-only id token, and every situs on this vendor's data has
            # letters (a street name, the city, "NC"), so "no letters" alone is enough to keep
            # this from ever eating a real situs line the way blindly space-stripping every
            # token would (a street address stripped of spaces is still a plain alnum run too).
            ids.append(re.sub(r"\s+", "", p))
        elif (portal is not None and portal.native_map6_space and " " in p and len(p) <= 24
              and re.match(r"^\d{6} \d+$", p)):
            # Scotland's own native MAP-LOT id is printed WITH its real separating space intact
            # (Portal.native_map6_space, "010044 02007") -- still the parcel id, not a situs,
            # once that space is ignored. The exact "6 digits, space, more digits" shape (no
            # letters, nothing before or after) keeps this from ever eating a real situs line.
            ids.append(re.sub(r"\s+", "", p))
        elif map_ref is not None and map_ref.search(p):
            continue
        elif situs is None and re.search(r"[A-Za-z]", p):
            situs = p
    real = units
    if not real and portal is not None and portal.real_without_units:
        real = bool(ids) and bool(parts) and not _PERSONAL.match(parts[0])
    if portal is not None and portal.pin_pad:
        n = len(portal.pin_pad)
        for i in list(ids):
            if i.isdigit() and len(i) >= 10 + n and i.endswith(portal.pin_pad) and i[:-n] not in ids:
                ids.append(i[:-n])
    return {"ids": ids, "situs": situs, "real": real}


def situs_street(situs: Optional[str], cities: tuple[str, ...] = ()) -> Optional[str]:
    """'105 FOX LN HUBERT NC 28539-4513' -> '105 FOX LN': the zip, the state and the county's own
    place name (else the words after the last street suffix) are cut off; the county prints no
    comma between the street and the city."""
    if not situs:
        return None
    s = _ZIP.sub("", situs.strip().upper())
    s = _STATE.sub("", s).strip()
    for c in sorted(cities, key=len, reverse=True):
        if s.endswith(" " + c):
            return s[: len(s) - len(c)].strip() or None
    toks = s.split()
    last = max((i for i, t in enumerate(toks) if t in _STREET_SUFFIX and i > 0), default=None)
    if last is not None and last < len(toks) - 1 and (s != situs.strip().upper()):
        return " ".join(toks[: last + 1])
    return s or None


#: the grid's cell order (year, bill, owner, description, original levy, balance, action, situs):
#: the ITSPublic builds (Onslow, Graham, Transylvania, Catawba); situs None = in the description
CELLS = (0, 1, 3, 4, 5, 6, 7, None)
#: the older ITSNet build (Brunswick, 2026-10-09): year, bill, account, owner, original levy,
#: balance, discovery year, description (parcel<br/>PIN), address ("1017 ANDOVER PL SE BOLIVIA
#: 28422 COUNTY"); no action cell
ITSNET_CELLS = (0, 1, 3, 7, 4, 5, None, 8)
#: top-80 check group (2026-10-09): six of the ten counties the roll scraper now reads on the
#: vendor's newer build. Read live that day (one search each): Anson, Granville, Harnett,
#: Yadkin print the Onslow cell order with the parcel in the description; Alleghany and Scotland
#: print the ITSNet order (account, owner, levy, balance, discovery year, description, address).
#: The board parcel is the portal's ParcelNumber (same as NC OneMap's parno where the county
#: prints one). Every one of them needs the full search model (full_model). Caswell and Jones print
#: no parcel id on their bills (situs only), and Person's ParcelNumber search answered nothing for
#: the three ids its own bills print (live 2026-10-09: parcel_not_found 3 of 3): a parcel verifier
#: cannot bind a row to them, so they stay out.
_NEWER_BUILD = {
    # live-verified 2026-10-17 (gap-sweep wave 6, tax-claim-has-checker): the scraper side
    # (counties_nc/nc_its_public_tax.py) was wired to this same base URL on 2026-10-09
    # alongside Anson/Granville/Harnett/Yadkin, but Duplin was never added here -- the
    # single largest county in this check's violation cluster (2,902 rows). Confirmed live
    # with 3 real board parcel ids ('09-747--','01-190--','10-557--'): all 3 resolve to
    # real bills (owner/situs/balance) under the default CELLS layout.
    "Duplin": ("https://www.bttaxpayerportal.com/ITSPublicDL", CELLS),
    "Anson": ("https://www.bttaxpayerportal.com/ITSPublicAN", CELLS),
    "Granville": ("https://tax.granvillecounty.org/ITSPublic", CELLS),   # AlternateParcelIdentifier, no AccountNumber
    "Harnett": ("https://cama.harnett.org/ITSPublicHT", CELLS),
    "Yadkin": ("https://www.bttaxpayerportal.com/ITSPublicYK", CELLS),
    "Alleghany": ("https://www.bttaxpayerportal.com/ITSPublicAL", ITSNET_CELLS),
    "Scotland": ("https://www.bttaxpayerportal.com/ITSPublicSC", ITSNET_CELLS),
    #: added 2026-11-16 (gap_matrix follow-up on the fresh 2026-11-16 sourced-not-built cluster):
    #: round 2 the SAME day declared Carteret "not in PORTALS at all... no JSON grid route, or a
    #: 0-record portal" (commit 5469b46e) on the strength of nc_its_public_tax.py's own
    #: UNREADABLE_PORTALS dict -- but that dict never actually names Carteret, only Clay/Swain/
    #: Surry/Warren/Gates. Live-checked directly: GET .../ITSPublicCE/TaxBillSearch answers 200
    #: (a 14,640-byte full-model page, the SAME size class as Warren's genuinely-live-but-empty
    #: page, not Clay/Swain's 6-is-two-KB old-build stub), and a real UnpaidBillsOnly/TaxYear=2025
    #: search answers 4,605 records with real non-personal-property bills (e.g. parcel
    #: 634603020856000, 2 KINGS LLC, $2,204.03 original / $52.39 due; 638617114393000, 2101 EVANS
    #: STREET LLC, $6,011.48 original / $52.77 due) -- round 2's claim was wrong for this one
    #: county. The grid prints the SAME ITSNET_CELLS order as Alleghany/Scotland/Brunswick
    #: (TaxYear, BillNumber, AccountNumber, AccountName1, OriginalBillAmount, TotalDue,
    #: DiscoveryYear, Description, Address -- read live), Description holding only the bare
    #: parcel id (no acreage suffix needed, the separate Address column carries the situs).
    "Carteret": ("https://www.bttaxpayerportal.com/ITSPublicCE", ITSNET_CELLS),
    #: added 2026-11-30 (gap_matrix sourced-not-built sweep, atty_tax_verified_confirmed): the
    #: scraper side (counties_nc/nc_its_public_tax.py) was wired to ITSPublicSU on 2026-11-29
    #: (the original ITSPublicSY guess 404s), landing 5,113 real 2025 rows, but was never added
    #: here -- no verifier entry at all, so this county's real rows can never be confirmed for
    #: this column. Live-checked directly 2026-11-30: a real 2025 search answers 7 named grid
    #: columns (TaxYear, BillNumber, AccountNumber, AccountName1, Description, OriginalBillAmount,
    #: TotalDue) -- no DiscoveryYear column and no separate Address column (situs lives in
    #: Description, same as Onslow/Graham/Transylvania/Catawba), so this is the CELLS layout,
    #: not ITSNET_CELLS (which needs a DiscoveryYear and a trailing Address column neither
    #: present here).
    "Surry": ("https://www.bttaxpayerportal.com/ITSPublicSU", CELLS),
    #: added 2026-11-30 (user-directed source-finding: Macon was wired into the scraper side
    #: the same day -- counties_nc/nc_its_public_tax.py's own PORTALS -- and both halves landed
    #: together, so this county was never without a verifier even briefly). Live-checked
    #: directly: a real multi-year search (2025: 1,729 rows; 2024: 1,105; 2020: 395) answers the
    #: same 7 named grid columns as Surry (TaxYear, BillNumber, AccountNumber, AccountName1,
    #: Description, OriginalBillAmount, TotalDue) -- no DiscoveryYear, no separate Address, situs
    #: lives in Description -- the CELLS layout, not ITSNET_CELLS.
    "Macon": ("https://tax.maconnc.org/ITSPublicMA", CELLS),
    #: added 2026-11-30 (same gap-sourcing pass as Macon above, wired alongside the scraper side
    #: so this county is never without a verifier even briefly). Live-checked directly: a real
    #: multi-year search (2025: 1,173 rows; 2024: 602; 2020: 104) answers 9 named grid columns
    #: INCLUDING DiscoveryYear and a separate Address column (TaxYear, BillNumber, AccountNumber,
    #: AccountName1, OriginalBillAmount, TotalDue, DiscoveryYear, Description, Address) -- the
    #: ITSNET_CELLS layout (same family as Alleghany/Scotland/Carteret/Brunswick), not CELLS.
    "Haywood": ("https://taxes.haywoodcountync.gov/ITSPublic", ITSNET_CELLS),
}
#: form fields beyond the common ones, read from each page's own .search-value inputs
_NEWER_EXTRA = {"Granville": dict(model_fields=("AlternateParcelIdentifier",), account_search=False),
                "Alleghany": dict(model_fields=("AlternateParcelIdentifier",)),
                # root-caused 2026-11-15, see Portal.native_map_lot_dash's docstring
                "Duplin": dict(native_map_lot_dash=True),
                # root-caused 2026-11-15, see Portal.native_map_lot_space's docstring
                "Harnett": dict(native_map_lot_space=True),
                # root-caused 2026-11-16, see Portal.native_map6_space's docstring
                "Scotland": dict(native_map6_space=True)}
for _county, (_base, _cells) in _NEWER_BUILD.items():
    PORTALS.setdefault(_county, Portal(_county, _base, "ParcelNumber", full_model=True,
                                       real_without_units=True, cells=_cells,
                                       **_NEWER_EXTRA.get(_county, {})))
_BY_COUNTY.update({k.lower(): v for k, v in PORTALS.items()})
#: what follows the zip in an ITSNet address cell (the taxing jurisdiction): cut, the zip kept so
#: situs_street() knows a place name precedes it
_AFTER_ZIP = re.compile(r"(\s\d{5}(?:-\d{4})?)\b.*$")


def parse_rows(payload: Any, portal: Optional[Portal] = None) -> list[dict]:
    """The bills of a GetSearchTableData answer (real property only), newest first."""
    yi, bi, oi, di, li, ki, ai, si = portal.cells if portal is not None else CELLS
    need = max(i for i in (yi, bi, oi, di, li, ki) if i is not None) + 1
    out = []
    for r in (payload.get("rows") if isinstance(payload, dict) else None) or []:
        cell = r.get("cell") if isinstance(r, dict) else None
        if not isinstance(cell, list) or len(cell) < need:
            continue
        year = tc.to_int(_text(cell[yi]))
        if not 1900 < year < 2100:
            continue
        d = parse_description(cell[di], portal)
        if not d["real"] or not d["ids"]:
            continue
        action = _text(cell[ai]) if ai is not None and len(cell) > ai else ""
        situs = d["situs"]
        if si is not None:
            situs = _AFTER_ZIP.sub(r"\1", _text(cell[si]) if len(cell) > si else "").strip() or None
        out.append({"year": year, "bill": _text(cell[bi]), "owner": _text(cell[oi]) or None,
                    "ids": d["ids"], "situs": situs, "original": _money(cell[li]),
                    "balance": _money(cell[ki]) or 0.0,
                    "in_tax_foreclosure": "foreclosure" in action.lower()})
    out.sort(key=lambda b: (-b["year"], b["bill"]))
    return out


_LABEL = re.compile(r'info-row-label">\s*([^<]+?)\s*:\s*</div>\s*<div[^>]*info-row-text[^>]*>([^<]*)</div>',
                    re.I)


def parse_view(text: str) -> dict:
    """The label/value pairs of a ViewTaxBill page ({'Current Balance': '0.00', ...})."""
    return {_html.unescape(k).strip(): _html.unescape(v).strip() for k, v in _LABEL.findall(text or "")}


def _date(v: Any) -> Optional[date]:
    s = str(v or "").strip()
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def paid_late(view: dict, year: int, county: str) -> dict:
    """Late-payment evidence of one paid bill from its ViewTaxBill page: paid late when the Last
    Payment Date is on or after the levy year's delinquency date (tax_calendar, NC: Jan 6 of
    Y+1)."""
    begin = tax_calendar.delinquent_after(year, "NC", county)
    last = _date(view.get("Last Payment Date"))
    bal = _money(view.get("Current Balance"))
    out: dict[str, Any] = {"paid_on": last.isoformat() if last else None,
                           "delinquent_from": begin.isoformat(), "paid_late": bool(last and last >= begin)}
    if bal:
        out["balance_on_bill_page"] = bal
    if last is None:
        out["no_payment_on_bill"] = True
    elif out["paid_late"]:
        out["last_late_payment_on"] = last.isoformat()
        out["late_payment_dates"] = [last.isoformat()]
    return out


# ---------------------------------------------------------------------------
# fetching (one session per portal per run, cache, health)
# ---------------------------------------------------------------------------

class PortalDown(RuntimeError):
    pass


class _PortalState:
    def __init__(self) -> None:
        self.cm: Any = None
        self.session: Any = None
        self.opened = 0.0
        self.failures = 0
        self.dead: Optional[str] = None


_RUNS: "weakref.WeakKeyDictionary[Any, dict]" = weakref.WeakKeyDictionary()


def _run(client: Any) -> dict:
    try:
        return _RUNS.setdefault(client, {"cache": {}, "portals": {}})
    except TypeError:                                   # not weak-referenceable: no sharing
        return {"cache": {}, "portals": {}}


def _headers(portal: Portal) -> dict:
    origin = re.match(r"^(https?://[^/]+)", portal.base).group(1)
    return {"X-Requested-With": "XMLHttpRequest", "Referer": f"{portal.base}/TaxBillSearch",
            "Origin": origin}


async def _close(st: _PortalState) -> None:
    cm, st.cm, st.session = st.cm, None, None
    if cm is not None:
        try:
            await cm.__aexit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass


async def _session(client: Any, portal: Portal) -> Any:
    st = _run(client)["portals"].setdefault(portal.county, _PortalState())
    if st.dead:
        raise PortalDown(st.dead)
    if st.session is None or time.monotonic() - st.opened > SESSION_MAX_AGE_S:
        await _close(st)
        cm = client.form_session()
        s = await cm.__aenter__()
        r = await s.get(f"{portal.base}/TaxBillSearch", timeout=TIMEOUT_S)
        if r.status != 200:
            await cm.__aexit__(None, None, None)
            raise RuntimeError(f"search page HTTP {r.status}")
        st.cm, st.session, st.opened = cm, s, time.monotonic()
    return st.session


def _failed(client: Any, portal: Portal, why: str) -> None:
    st = _run(client)["portals"].setdefault(portal.county, _PortalState())
    st.failures += 1
    st.session = None                       # the next call opens a fresh session
    if st.failures >= PORTAL_MAX_FAILURES:
        st.dead = f"{st.failures} failures in a row this run, last {why}"[:200]


def _ok(client: Any, portal: Portal) -> None:
    _run(client)["portals"].setdefault(portal.county, _PortalState()).failures = 0


def search_model(portal: Portal, field: str, value: str) -> dict:
    """The search-input model posted to GetSearchTablePartial: the field and the paid-bills flag
    (Onslow, Graham), or every .search-value field of the form with only `field` filled
    (Portal.full_model: Transylvania, Catawba answer an empty body to anything less).

    field == "OwnerName" (Portal.name_search) is synthetic: `value` is the owner's raw text,
    split here into the form's own OwnerLastName/OwnerFirstName fields (live-confirmed on
    Davidson 2026-10-18: a minimal {OwnerLastName, OwnerFirstName, SortBy} body, no ParcelNumber/
    AccountNumber/etc. fields at all, returns real bills -- SortBy is required even outside
    full_model, unlike every other field this function handles)."""
    if field == "OwnerName":
        last, first = _split_owner_name(value)
        if not portal.full_model:
            return {"PageSize": "50", "OwnerLastName": last, "OwnerFirstName": first,
                    "UnpaidBillsOnly": "false", "SortBy": "AccountName1-Asc"}
        model = {"PageSize": "50", "OwnerLastName": last, "OwnerFirstName": first,
                 "ParcelNumber": "", "ParcelSearch": "false", "TaxYear": "", "BillNumber": "",
                 "UnpaidBillsOnly": "false", "FormattedPropertyAddress": "",
                 "SortBy": "AccountName1-Asc"}
        if portal.account_search:
            model["AccountNumber"] = ""
        for f in portal.model_fields:
            model[f] = ""
        return model
    if not portal.full_model:
        model = {"PageSize": "50", field: value, "UnpaidBillsOnly": "false"}
        if field == "ParcelNumber":
            model["ParcelSearch"] = "false"
        return model
    model = {"PageSize": "50", "OwnerLastName": "", "OwnerFirstName": "", "ParcelNumber": "",
             "ParcelSearch": "false", "TaxYear": "", "BillNumber": "", "UnpaidBillsOnly": "false",
             "FormattedPropertyAddress": "", "SortBy": "AccountName1-Asc"}
    if portal.account_search:
        model["AccountNumber"] = ""
    for f in portal.model_fields:
        model[f] = ""
    model[field] = value
    return model


async def search(client: Any, portal: Portal, field: str, value: str) -> list[dict]:
    """Every real-property bill the portal returns for one search (all years), cached per run."""
    run = _run(client)
    ck = ("search", portal.county, field, value)
    if ck in run["cache"]:
        return run["cache"][ck]
    try:
        s = await _session(client, portal)
        hdr = _headers(portal)
        model = search_model(portal, field, value)
        r = await s.post_form(f"{portal.base}/TaxBillSearch/GetSearchTablePartial/", model,
                              headers=hdr, timeout=TIMEOUT_S)
        if r.status != 200:
            raise RuntimeError(f"search HTTP {r.status}")
        table = (re.findall(r'PopulateTable\("([^"]+)"', r.text) or ["PayTaxBills"])[0]
        bills: list[dict] = []
        other = 0
        for page in range(1, MAX_PAGES + 1):
            form = {"Page": str(page), "NumRows": str(NUM_ROWS), "Table": table}
            if portal.full_model:
                form["PostData"] = ""
            d = await s.post_form(f"{portal.base}/TaxBillSearch/GetSearchTableData", form,
                                  headers=hdr, timeout=TIMEOUT_S)
            if d.status != 200:
                raise RuntimeError(f"table HTTP {d.status}")
            payload = json.loads(d.text)
            if not isinstance(payload, dict) or not isinstance(payload.get("rows"), list):
                raise ValueError("not a result table")
            got = parse_rows(payload, portal)
            other += len(payload["rows"]) - len(got)
            bills += got
            if page >= tc.to_int(payload.get("total")) or not payload["rows"]:
                break
    except PortalDown:
        raise
    except Exception as exc:  # noqa: BLE001
        _failed(client, portal, f"{type(exc).__name__}: {str(exc)[:120]}")
        raise
    _ok(client, portal)
    run["cache"][ck] = bills
    run["cache"][("other",) + ck] = other
    return bills


def other_bills(client: Any, portal: Portal, field: str, value: str) -> int:
    """How many bills a cached search answered that are not real property (personal property,
    supplemental bills): 0 when the search was not made."""
    return int(_run(client)["cache"].get(("other", "search", portal.county, field, value)) or 0)


async def view(client: Any, portal: Portal, year: int, bill: str) -> dict:
    """The ViewTaxBill label/values of one bill, cached per run. Never counts against the portal's
    health (an old bill the county purged must not take the county out of the run)."""
    run = _run(client)
    ck = ("view", portal.county, year, bill)
    if ck in run["cache"]:
        return run["cache"][ck]
    s = await _session(client, portal)
    r = await s.post_form(f"{portal.base}/TaxBillSearch/ViewTaxBill",
                          {"taxYear": str(year), "billNumber": str(bill)},
                          headers=_headers(portal), timeout=TIMEOUT_S)
    if r.status != 200:
        raise RuntimeError(f"bill page HTTP {r.status}")
    v = parse_view(r.text)
    if "Current Balance" not in v:
        raise ValueError("not a bill page")
    run["cache"][ck] = v
    return v


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

_KEYS = ("payment_history", "reason", "url", "county", "tax_parcel", "tax_parcel_from", "board_parcel", "searched",
         "latest_levy_year", "latest_delinquent_eligible_levy", "delinquent_by_year",
         "total_delinquent", "years_delinquent", "under_500", "de_minimis", "not_yet_delinquent_due",
         "flags", "claimed_years", "bills_checked", "owner_match", "note", "error", "portal_health",
         "address_relation", "address_binding", "address_matches", "address_pins",
         "followed_from_parcel", "followed_because", "address_owner_match", "history_from_levy",
         "history_bills_read", "history_complete", "late_levy_years", "late_payment_dates",
         "chronic_claim", "current_claim_basis", "tax_parcel_row_own", "owner_corroborated_by")


def public_evidence(ev: dict) -> dict:
    return tc.pick(ev, _KEYS)


def _res(verdict: str, ev: dict) -> VerificationResult:
    return result(SIGNAL, verdict, public_evidence(ev), source=SOURCE, version=VERSION,
                  verifier=_NAME)


def bills_of(bills: list[dict], parcel_key: str) -> list[dict]:
    return [b for b in bills if parcel_key in {tc.alnum(i) for i in b["ids"]}]


def _parcel_key_of(bill: dict, wanted: frozenset) -> str:
    """The id of a bill that is one of `wanted`, else its first id."""
    keys = [tc.alnum(i) for i in bill["ids"]]
    for k in keys:
        if k in wanted:
            return k
    return keys[0] if keys else ""


def _addresses(bills: list[dict], portal: Portal) -> list[str]:
    """The parcel's CURRENT situs street(s): those on its newest tax year's bills."""
    if not bills:
        return []
    top = max(b["year"] for b in bills)
    return list(dict.fromkeys(s for b in bills if b["year"] == top
                              for s in [situs_street(b.get("situs"), portal.cities)] if s))


def _set_binding(ev: dict, how: str) -> None:
    if "followed_from_parcel" not in ev:
        ev["address_binding"] = how


async def verify(row: dict, client, *, today: Optional[date] = None) -> VerificationResult:
    today = today or date.today()
    portal = portal_of(row)
    claimed = claimed_years(row)
    ev: dict[str, Any] = {"county": (portal.county if portal else row.get("county")),
                          "board_parcel": row.get("parcel_id"), "claimed_years": claimed}
    if portal is None:
        return _res("unconfirmed", dict(ev, reason="no_portal"))
    ev["url"] = f"{portal.base}/TaxBillSearch"
    plan = searches(row, portal)
    own, exact = row_parcel_ids(row)
    if not plan:
        if not (portal.address_search and tc.address_query(row.get("street_address"))):
            return _res("unconfirmed", dict(ev, reason="parcel_unresolvable"))
        # no parcel number at all: the parcel that carries the row's address, if exactly one
        return await _by_address(row, client, portal, claimed, today, ev, own, exact)

    bills: list[dict] = []
    searched = []
    for field, value, src in plan[:MAX_SEARCHES]:
        try:
            found = await search(client, portal, field, value)
        except PortalDown as exc:
            return _res("unconfirmed", dict(ev, reason="portal_unhealthy", portal_health=str(exc)[:200]))
        except Exception as exc:  # noqa: BLE001
            return _res("unconfirmed", dict(ev, reason="fetch_failed",
                                            error=f"{type(exc).__name__}: {str(exc)[:160]}"))
        # OwnerName, like AccountNumber, is not a parcel identifier -- the searched text itself
        # must never count as a match, only the row's own known parcel numbers can
        want = own if field in ("AccountNumber", "OwnerName") else own | {tc.alnum(value)}
        mine = [b for b in found if want & {tc.alnum(i) for i in b["ids"]}]
        searched.append({"by": field, "from": src, "bills": len(mine)})
        if mine:
            key = _parcel_key_of(mine[0], frozenset(want))
            bills = bills_of(mine, key)
            ev.update(tax_parcel=next((i for i in mine[0]["ids"] if tc.alnum(i) == key), key),
                      tax_parcel_from=src)
            break
    ev["searched"] = searched
    if not bills:
        if not own and any(other_bills(client, portal, f, v) for f, v, _ in plan[:MAX_SEARCHES]):
            # the roll row names no parcel and its account holds only personal-property bills
            # (Transylvania's roll lists business personal property with parcel "Escrow :")
            return _res("unconfirmed", dict(ev, reason="personal_property_only"))
        return _res("unconfirmed", dict(ev, reason="parcel_not_found"))
    return await _decide(row, client, portal, bills, claimed, today, ev, can_follow=True,
                         own=own, exact=exact)


async def _by_address(row: dict, client, portal: Portal, claimed: list[int], today: date,
                      ev: dict, own: frozenset, exact: frozenset) -> VerificationResult:
    query = tc.address_query(row.get("street_address"))
    try:
        found = await search(client, portal, "FormattedPropertyAddress", query)
    except PortalDown as exc:
        return _res("unconfirmed", dict(ev, reason="portal_unhealthy", portal_health=str(exc)[:200]))
    except Exception as exc:  # noqa: BLE001
        return _res("unconfirmed", dict(ev, reason="fetch_failed",
                                        error=f"{type(exc).__name__}: {str(exc)[:160]}"))
    carry = await _carriers(row, client, portal, found)
    ev["searched"] = [{"by": "FormattedPropertyAddress", "from": "row_address", "bills": len(found)}]
    ev["address_matches"] = len(carry)
    if len(carry) != 1:
        return _res("unconfirmed", dict(ev, reason="address_not_found" if not carry
                                        else "address_parcel_mismatch"))
    key, pbills = next(iter(carry.items()))
    ev.update(tax_parcel=key, tax_parcel_from="address_search")
    _set_binding(ev, "address_search")
    return await _decide(row, client, portal, pbills, claimed, today, ev, can_follow=False,
                         own=own, exact=exact, bound=True)


async def _carriers(row: dict, client, portal: Portal, found: list[dict],
                    exclude: frozenset = frozenset()) -> dict[str, list[dict]]:
    """{parcel key: its bills} of the parcels in an address-search answer whose CURRENT situs
    carries the row's address (each candidate's own bills are read: the answer holds only the
    bills whose text matched)."""
    addr = row.get("street_address")
    cands: list[str] = []
    for b in found:
        if tc.address_relation(addr, situs_street(b.get("situs"), portal.cities)) != "match":
            continue
        k = tc.alnum(b["ids"][0])
        if k and not (exclude & {tc.alnum(i) for i in b["ids"]}) and k not in cands:
            cands.append(k)
    out: dict[str, list[dict]] = {}
    for k in cands[:MAX_ADDRESS_CANDIDATES]:
        first = next(b["ids"][0] for b in found if tc.alnum(b["ids"][0]) == k)
        pb = bills_of(await search(client, portal, "ParcelNumber", first), k)
        if any(tc.address_relation(addr, a) == "match" for a in _addresses(pb, portal)):
            out[k] = pb
    return out


async def _bind(row: dict, client, portal: Portal, parcel_key: str, bills: list[dict], ev: dict,
                *, can_follow: bool, own: bool) -> tuple[str, Any]:
    """("ok", None), ("follow", (key, bills)) or ("unconfirmed", reason): tax_lien_ptscloud._bind's
    rule on this portal."""
    query = tc.address_query(row.get("street_address"))
    if query is None:
        if not own:
            return "unconfirmed", "roll_block_unbound"
        _set_binding(ev, "no_row_address")
        return "ok", None
    addr = row.get("street_address")
    rels = {tc.address_relation(addr, a) for a in _addresses(bills, portal)}
    rel = "match" if "match" in rels else "conflict" if "conflict" in rels else "unknown"
    ev["address_relation"] = rel
    if rel == "match":
        _set_binding(ev, "bill_address")
        return "ok", None
    if not portal.address_search:
        if rel == "conflict" or not own:
            return "unconfirmed", "address_parcel_mismatch" if rel == "conflict" else "roll_block_unbound"
        _set_binding(ev, "unverified")
        return "ok", None
    try:
        found = await search(client, portal, "FormattedPropertyAddress", query)
        mine = frozenset(tc.alnum(i) for b in bills for i in b["ids"]) | {parcel_key}
        carry = await _carriers(row, client, portal, found, exclude=mine)
    except PortalDown:
        return "unconfirmed", "portal_unhealthy"
    except Exception as exc:  # noqa: BLE001
        ev["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return "unconfirmed", "address_search_failed"
    ev["address_matches"] = len(carry)
    if carry:
        if can_follow and len(carry) == 1:
            return "follow", next(iter(carry.items()))
        ev["address_pins"] = sorted(carry)[:4]
        return "unconfirmed", "address_parcel_mismatch"
    if rel == "conflict":
        return "unconfirmed", "address_not_found"
    if not own:
        return "unconfirmed", "roll_block_unbound"
    _set_binding(ev, "unverified")
    return "ok", None


def owner_gate(ev: dict, parcel_key: str, exact: frozenset) -> Optional[str]:
    cat = ev.get("owner_match")
    if cat in (None, "same"):
        return None
    if parcel_key in exact:
        ev["owner_corroborated_by"] = "pin_exact"
        return None
    return "bill_owner_differs" if cat == "different" else "bill_owner_partial"


async def _decide(row: dict, client, portal: Portal, bills: list[dict], claimed: list[int],
                  today: date, ev: dict, *, can_follow: bool, own: frozenset = frozenset(),
                  exact: frozenset = frozenset(), bound: bool = False) -> VerificationResult:
    county = portal.county
    latest = bills[0]
    parcel_key = tc.alnum(ev.get("tax_parcel") or "")
    ev["latest_levy_year"] = latest["year"]
    delinquent: dict[int, float] = {}
    current: dict[int, float] = {}
    flags: set[str] = set()
    owed_owners: list[Any] = []
    for b in bills:
        if b["balance"] <= 0:
            continue
        if tax_calendar.levy_year_is_delinquent(b["year"], "NC", county, today):
            delinquent[b["year"]] = round(delinquent.get(b["year"], 0.0) + b["balance"], 2)
            owed_owners.append(b["owner"])
            if b["in_tax_foreclosure"]:
                flags.add("in_tax_foreclosure")
        else:
            current[b["year"]] = round(current.get(b["year"], 0.0) + b["balance"], 2)
    ev["owner_match"] = tc.owner_category(row.get("owner_name"), [latest["owner"], *owed_owners])
    ev["delinquent_by_year"] = {str(y): a for y, a in sorted(delinquent.items(), reverse=True)}
    ev["total_delinquent"] = tc.money_total(delinquent)
    ev["years_delinquent"] = len(delinquent)
    ev["not_yet_delinquent_due"] = {str(y): a for y, a in sorted(current.items(), reverse=True)}
    if flags:
        ev["flags"] = sorted(flags)
    ev["tax_parcel_row_own"] = parcel_key in own

    if bound:
        action, what = "ok", None
    elif delinquent and parcel_key in exact:
        # the row's own parcel NUMBER: the bills are the row's whatever address the county printed
        if tc.address_query(row.get("street_address")):
            rels = {tc.address_relation(row.get("street_address"), a) for a in _addresses(bills, portal)}
            ev["address_relation"] = ("match" if "match" in rels else "conflict"
                                      if "conflict" in rels else "unknown")
        _set_binding(ev, "parcel_number")
        action, what = "ok", None
    else:
        action, what = await _bind(row, client, portal, parcel_key, bills, ev,
                                   can_follow=can_follow, own=ev["tax_parcel_row_own"])
    if action == "follow":
        key2, bills2 = what
        owner_addr = tc.owner_category(row.get("owner_name"), [bills2[0]["owner"]])
        if not tc.needs_proof(row.get("street_address"), _addresses(bills, portal)):
            choice, why = "follow", "parcel_names_no_usable_address"
        else:
            choice, why = tc.account_choice(
                own_retired=False,
                resolved=tc.parcel_resolved(row) and ev.get("tax_parcel_from") == "board_parcel",
                own_owner=ev.get("owner_match"), address_owner=owner_addr)
        if choice == "ambiguous":
            return _res("unconfirmed", dict(ev, reason=why, address_pins=[key2],
                                            address_owner_match=owner_addr))
        ev2 = {k: ev.get(k) for k in ("county", "board_parcel", "claimed_years", "url", "searched")}
        ev2.update(tax_parcel=next((i for i in bills2[0]["ids"] if tc.alnum(i) == key2), key2),
                   tax_parcel_from="address_search", followed_from_parcel=ev.get("tax_parcel"),
                   address_binding="followed", followed_because=why)
        return await _decide(row, client, portal, bills2, claimed, today, ev2, can_follow=False,
                             own=own, exact=exact, bound=True)
    if action == "unconfirmed":
        return _res("unconfirmed", dict(ev, reason=what))

    if delinquent:
        ev["under_500"] = ev["total_delinquent"] < 500
        ev["de_minimis"] = ev["total_delinquent"] < tc.DE_MINIMIS
        why_not = owner_gate(ev, parcel_key, exact)
        if why_not:
            return _res("unconfirmed", dict(ev, reason=why_not))
        return _res("confirmed", ev)

    # nothing late is owed and the parcel is the row's: stale / refuted / unconfirmed from history
    last_ok = tax_calendar.latest_delinquent_levy_year("NC", county, today)
    if latest["year"] < last_ok:
        return _res("unconfirmed", dict(ev, reason="parcel_record_ended",
                                        latest_delinquent_eligible_levy=last_ok))
    paid: dict[int, dict] = {}
    for b in bills:
        if not tax_calendar.levy_year_is_delinquent(b["year"], "NC", county, today):
            continue
        if b["year"] not in paid or (b["original"] or 0) > (paid[b["year"]]["original"] or 0):
            paid[b["year"]] = b
    order = [y for y in claimed if y in paid]
    for y in sorted(paid, reverse=True)[:2]:
        if y not in order:
            order.append(y)
    decision = order[:MAX_BILL_CHECKS]
    claimed_set = set(claimed)
    extra = sorted((y for y in paid if y not in decision
                    and (y >= tc.HISTORY_FROM_LEVY or y in claimed_set)), reverse=True)
    todo = (decision + extra)[:MAX_HISTORY_VIEWS]
    truncated = len(decision) + len(extra) > len(todo)
    checked = []
    for y in todo:
        b = paid[y]
        try:
            v = await view(client, portal, y, b["bill"])
        except PortalDown as exc:
            return _res("unconfirmed", dict(ev, reason="portal_unhealthy", portal_health=str(exc)[:200]))
        except Exception as exc:  # noqa: BLE001
            checked.append({"year": y, "bill": b["bill"], "error": f"{type(exc).__name__}: {str(exc)[:100]}"})
            continue
        checked.append({"year": y, "bill": b["bill"], **paid_late(v, y, county)})
    ok = [c for c in checked if "error" not in c]
    late_years = {c["year"]: c for c in ok if c["paid_late"]}
    complete = not truncated and len(ok) == len(checked)
    ev["bills_checked"] = checked
    ev["payment_history"] = ph.public_block(
        [{"year": c["year"], "paid_on": c.get("paid_on"), "owed": c.get("balance_on_bill_page")}
         for c in checked])
    ev.update(history_from_levy=tc.HISTORY_FROM_LEVY, history_bills_read=len(ok),
              history_complete=complete, late_levy_years=sorted(late_years),
              late_payment_dates={str(y): late_years[y]["late_payment_dates"] for y in sorted(late_years)},
              chronic_claim=tc.history_claims(late_years, complete))
    if any(c.get("balance_on_bill_page") for c in ok):
        return _res("unconfirmed", dict(ev, reason="bill_page_disagrees"))
    first_seen = tc.first_seen_date(row)
    dchecks = checked[:len(decision)]
    claimed_late = sorted(c["year"] for c in ok if c["paid_late"] and c["year"] in claimed_set)
    decision_late = sorted(c["year"] for c in dchecks if c.get("paid_late"))
    seen_late = sorted(c["year"] for c in ok if c["paid_late"] and tc.paid_after_seen(
        first_seen, date.fromisoformat(c["delinquent_from"]), c.get("last_late_payment_on")))
    if claimed_late or decision_late or seen_late:
        ev["current_claim_basis"] = ("claimed_year_paid_late" if claimed_late
                                     else "latest_year_paid_late" if decision_late
                                     else "paid_late_after_first_seen")
        return _res("stale", ev)
    if not checked:
        return _res("unconfirmed", dict(ev, reason="no_paid_bill_to_check"))
    if all("error" in c for c in dchecks):
        return _res("unconfirmed", dict(ev, reason="bill_details_unreadable"))
    if any(c.get("no_payment_on_bill") for c in dchecks):
        return _res("unconfirmed", dict(ev, reason="no_payment_on_bill"))
    if current:
        ev["note"] = "only the current levy is unpaid; it is not delinquent yet"
    ev["current_claim_basis"] = ("claimed_years_on_time" if claimed_set & set(decision)
                                 else "latest_year_on_time")
    return _res("refuted", ev)
