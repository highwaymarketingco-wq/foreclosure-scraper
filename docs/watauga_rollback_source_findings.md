# Watauga County NC rollback-exposure source (task t_84f13bd1, 2026-12-09)

VERDICT: BUILDABLE (bulk, free, no login/CAPTCHA/WAF).

## Source
- ArcGIS REST: https://gissvr.watgov.org/arcgis/rest/services/TaxParcels/parcelsdbf/MapServer/0
  (county GIS host, open GET, no token, maxRecordCount 1000, supports resultOffset paging).
- The bill-search page (wataugacounty.org/App_Pages/Dept/Tax/searchbills.aspx) is a per-row ASP.NET
  WebForms form (200, ~147 KB, no captcha marker). It carries no use-value fields, so it is NOT the
  rollback source. Per-row only; not needed.

## Access / compliance (checked live 2026-12-09)
- Layer metadata and queries returned 200 with real JSON: layer name parcelsdbf, 1000 cap, 1,579 count.
- No login, CAPTCHA or WAF seen. gissvr.watgov.org/robots.txt = 404 (no restrictions).
  wataugacounty.org/robots.txt does not disallow Tax pages (only ParksRec/Deeds DocSearch/IT/BOC forms/ppdr).
- No bypass attempted or needed.

## Join key
PIN, dashed format (e.g. 1869-37-2760-000), matches board Watauga parcel_ids. Also available: PID,
PARCELID, TXACCOUNT, TXACCTNAME (owner), PROPADDRES.

## Rollback / PUV exposure fields
No field literally named "deferred" or "PUV". Layer has market vs taxable values:
APLANDVAL, APBLDGVAL, APTOTALVAL (appraised) and TAXLAND, TAXBLDG, TAXTOTAL (taxable).
Deferred value = APTOTALVAL - TAXTOTAL. Query: where=TAXTOTAL < APTOTALVAL AND APTOTALVAL > 0
-> 1,579 parcels (of ~47K). Caveat: gap is a floor and inferred (exemptions can also lower taxable
value); rollback tax itself (3 prior yrs + current, G.S. 105-277.4(c)) is not provided.
Other useful: PCLCLASS, LANDUSE, TX_ACREAGE, DEEDBOOK/DEEDPAGE, DATERECORD, SALEPRICE.

## Sample rows (live)
PIN 1869-37-2760-000 | LOFLIN,PAUL STEVEN | R1 R00 | 36.452 ac | APLANDVAL 320700 -> TAXLAND 12900 | gap 307,800
PIN 1869-39-2822-000 | MINTON, DAVID CLAY | R1 R00 | 11.715 ac | 109200 -> 6400 | gap 102,800
PIN 1869-39-9515-000 | COLE, WANDA | R1 R00 | 11.592 ac | 135100 -> 6300 | gap 128,800

## Existing code
Already written (untracked, uncommitted) by sibling task t_5006709f:
src/foreclosure_scraper/enrichment_watauga_rollback_exposure.py and
scripts/backfill_watauga_rollback_exposure.py. They use exactly this endpoint and join. Remaining work
is to run/commit the backfill (use the board lock), not more source research.
