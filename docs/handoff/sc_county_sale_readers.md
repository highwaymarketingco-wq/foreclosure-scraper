## SC county sale-list readers (2026-12-29, item R8)

`scripts/apply_sc_county_sale_results.py` reads Pickens results 2024-2026, Georgetown sold 2024/2025, 2026 list and FLC list, and Beaufort redemption lists 2025/2026 (internal block `raw.sc_county_sale`).

Not read:
- York: `yorkcountysc.gov` and `yorkcountygov.com/taxes` answered HTTP 403. Left alone.
- Spartanburg: `spartanburgcounty.gov` pages answered HTTP 403. Left alone.
- Sumter: county page gives the 2026 sale date (Dec 8) but links no parcel list, so no row is dated from it.

Pickens and Georgetown results and FLC lists do not say whether a sold parcel was later redeemed, so past 12 months they give "sold, date unknown", never "redemption over". Pickens FORFEIT rows and "$ -" prices are not sold (BF, bid off to the Forfeited Land Commission, stays `flc`).
