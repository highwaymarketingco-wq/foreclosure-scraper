## SC county sale-list readers (2026-12-29, item R8)

`scripts/apply_sc_county_sale_results.py` reads Pickens results 2024-2026, Georgetown sold 2024/2025, 2026 list and FLC list, and Beaufort redemption lists 2025/2026 (internal block `raw.sc_county_sale`).

Not read:
- York: `yorkcountysc.gov` and `yorkcountygov.com/taxes` answered HTTP 403. Left alone.
- Spartanburg: `spartanburgcounty.gov` pages answered HTTP 403. Left alone.
- Sumter: county page gives the 2026 sale date (Dec 8) but links no parcel list, so no row is dated from it.

Pickens and Georgetown results and FLC lists do not say whether a sold parcel was later redeemed, so past 12 months they give "sold, date unknown", never "redemption over". Pickens FORFEIT rows and "$ -" prices are not sold (BF, bid off to the Forfeited Land Commission, stays `flc`).

### 2026-12-30: current-cycle pre-sale lists

Added Bamberg (9 Nov), Colleton (11 Dec), Greenville (19-20 Oct), Lexington real estate (2 Nov), Marion (2 Nov), Orangeburg (14 Dec), Saluda (8 Dec), Williamsburg (17 Nov). Every parcel on a list is "listed", never "sold". The date goes into `raw.sc_county_sale` and `raw.sc_tax_stage.sale_date`, not the row's `sale_date`: a past date there demotes the lead, and listed parcels are often paid before the sale. A sale row with no date and on no list carries `date_status: "no published date"` and why. Williamsburg's suffixed (mobile home) numbers are taken only when the owner's name agrees.

Not read: Sumter (list not linked), Chesterfield and Calhoun (no list link on the page), Cherokee (the posted 2026 notice is an image), Oconee (no sale date published), Berkeley, York and Spartanburg (403), Kershaw list (403).
