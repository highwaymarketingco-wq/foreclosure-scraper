# Live verification of hand-off rows (t_50370123) - PARTIAL

Status: 15 of the 40 would-be-new rows read against the live record; 0 of the 20 board rows; the 20 hand-read rows could not be identified (no report or kanban card by the dupes-and-noops session was findable in kanban.db or docs/reports). ~30 lookups used, 2Captcha spend about $0.05 (balance 17.18 before). No board writes.

## How the walled sites open (reproducible, $0.003 per notice)
- scpublicnotices.com / ncnotices.com: Details.aspx?ID=N opened directly shows an EMPTY body ("problem loading the search results page"). It only works from inside a search session: Search.aspx, exact-phrase search (case number or party name), click the grid's view button, solve Cloudflare Turnstile with 2Captcha (sitekey on .cf-turnstile, inject into cf-turnstile-response), click "I Agree, View Notice". Search covers only the last ~60 days: older rows (e.g. ID 985318 Watauga, 882752 Henderson, 657289 Oconee witt) return NO RESULTS and cannot be verified.
- The live page shows at most 1,000 characters of notice body. So an address deep in a notice is not available even live.
- Browser harness drops its websocket after about 1 to 3 solved lookups; each call needs a fresh tab.

## Results per row (site / type: row type -> live)
SC notices
- 45626 foreclosure_sale 2026-CP-39-00468 Pickens: RIGHT (Master in Equity sale, Cardinal Financial v. Joseph Edwards). Live shows sale date Nov 2 2026 (already past) and a metes-and-bounds description, no street address.
- 45671 lis_pendens 2026-CP-37-00794 Oconee: type WRONG-ish. Live notice is a mortgage foreclosure summons (Carrington v. McDaniel et al., US/HUD, SCDOR named, complaint and lis pendens filed Aug 26 2026). A real foreclosure filing; typed lis_pendens, no plaintiff/defendants/filed date captured. Case no right.
- 45994 lis_pendens 2026-CP-40-06779 Richland: WRONG. Lakita S. Anderson v. Megan Nicole George, a plain civil summons, no property, no mortgage. Not a lead.
NC notices
- 49798 foreclosure_sale Cleveland: RIGHT (HUD-insured deed of trust, borrower deceased, published Dec 21). Heirship angle (borrower died) is in live text, not captured.
- 49885/49886 (same Moore notice, Columbia vs Polk): WRONG on county and duplicated. Live: Jacqueline Spaulding Moore, Columbus County (Book 1038 Page 398), amended notice published Dec 3. Row 49886 says Polk, row 49885 Columbus; one typed foreclosure_sale, the other lis_pendens. Two rows for one notice.
- 49929 probate_notice Wake 26E001613-910: RIGHT (Joyce Ann Brunson, claims by Mar 2 2027, Administrator Selechia Mack, Holly Springs).
- 50061 probate_notice Orange: RIGHT (Philip Eaton Leinbach, executor David Timothy Leinbach, claims by Feb 27 2027).
- 50110 tax_lien Cleveland 26CV002766-220: type WRONG label. Live is a NOTICE OF TAX FORECLOSURE SALE (county v. Bobby Joe Short deceased, 5 heirs named, Kings Mountain lienholder). That is tax_foreclosure / heirship, a high-value lead, labelled tax_lien. Defendants and heirs not captured.
- 50128 foreclosure_sale Burke 26SP000318-110: type right (Kellerman deed of trust, sale Jan 6 2027 11:00 at Burke courthouse, Book 2697 Page 136). Street address field is garbage ("127860 IN THE GENERAL COURT ... SUPERIOR COURT"). Sale date not captured.
- 50130 foreclosure_sale Burke 26SP000276-110: type right, but the sale was Dec 16 (already held) and the live notice has Address of Property 301 Louise Ave NE, Valdese NC 28690; row address is "00 p.m.Place". Record owners Myranda Ellen and William Albert Parish, trustee Philip A. Glass, original beneficiary SECU, DOT Book 2712 Page 859: none captured. Row is stale and should not be new.
- 50131 divorce_notice Mecklenburg 26CV057968-590: RIGHT (Perea Perez v. Saenz, absolute divorce filed Oct 8 2026). Row 50132 is a duplicate of the same notice.
- 50140 probate_notice Polk 26E000190-740: RIGHT (John Rote Kreider III, administrator Elizabeth Kreider, claims by Mar 16 2027).
- 49878 Watauga, 49910 Henderson, 45670 Oconee: not found in the live 60-day window, unverifiable.
- Not run (browser dropped): 46023, 46024 (Calhoun tax-title litigation typed tax_lien), 46122 (row text reads as a timeshare default, typed tax_sale), 46095 (Aiken delinquent tax sale), 46247/47274/46241 (multi-estate lists), 50142, all SC Public Index and NC eCourts rows, all 20 board rows.

## Tally so far (new rows, notices only)
Checked 15 rows: right 7 (45626, 49798, 49929, 50061, 50131, 50140, 50130 type only), wrong 5 (45994, 49886 county, 49885/49886 duplicate, 50110 type, 45671 type), usable-but-fields-missing 3.
Fields the live record has that we miss: property address (50130), sale date (50128, 50130, 45626), record owner/defendants/heirs (50110, 45671, 50130), trustee, deed-of-trust book/page, filing date.
Likely systemic: a case-number-only civil summons gets lis_pendens (45994); county taken from the publication, not the notice (49886); one notice emitted twice under two types; tax foreclosure typed tax_lien (50110, same as the example the task gave); address regex catches boilerplate.
