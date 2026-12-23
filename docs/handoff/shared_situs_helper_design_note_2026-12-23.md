# One shared "same house" test: design note, not applied (2026-12-23)

`src/foreclosure_scraper/situs_match.py` (`same_street_address`) compares house number, the WHOLE
street name and the suffix (suffixes normalised, directionals and unit designators dropped).
It is used today only by the county-phone guard (`enrichment_county_phone._situs_agrees`).
Two other places decide "same property address" with their own logic. Swapping either is a
board-wide check change and needs board-wide before/after counts first.

## 1. Owner-mailing absentee test (`enrichment_owner_mailing._is_absentee`)
- Asks a different question: does the owner mail to the property? Not absentee when the
  normalised situs is a SUBSTRING of the mailing, or every situs word appears somewhere in the
  mailing (token subset, added for subdivision-prefixed situs such as Anderson's).
- Differences from the helper: no suffix normalisation ('ROAD' vs 'RD', 'NC 126' vs
  'NC HWY 126' read as different); word-subset ignores order and position, so a situs whose
  words all occur in a longer mailing street passes; no house-number requirement beyond
  "some digit token".
- Dry count on the Mac board (620,845 rows with an inline owner-mailing block), stored
  `absentee` against `not same_street_address(block situs or row address, mailing)`:
  - same decision: 429,239
  - not comparable (no house number on one side, PO boxes): 136,885
  - stored absentee, helper says same house: 47,147
  - stored not absentee, helper says different address: 7,574
- The 47,147 need a look before anything else: samples show a mailing that begins with the
  block's own situs ('61 HARWOOD RD' / '61 HARWOOD RD BARNARDSVILLE NC 28709') stored as
  absentee. Either the stored flag was computed against the row's address, not the block's
  situs, or it is stale. Cause not established. Absentee is a scored input and gates WARM.

## 2. Storm matcher (`enrichment_helene_damage`)
- Joins on parcel id first, then on an address KEY (`_normalize_addr`) looked up in an index;
  both sides need a real house number. It is an exact-key join, not a pairwise comparison, so
  it cannot produce the first-word mistake. The risk there is the parcel join on an id that is
  not the county's parcel id (the Asheville permit key), not the address logic.
- Swapping in the helper would mean replacing an index lookup with pairwise tests; no flip
  count was made because the stored block does not keep the damage record's own address on
  every row.

## Recommendation
Leave both. Investigate the 47,147 stored-absentee rows as its own task; give the storm
matcher the same county parcel-format check the phone guard has.
