# HOT verification, counts only (task t_fa6a64be, 2026-12-24)

No names, addresses, parcels or phones here. Detail is in the private file outside the repo. No board writes, no contact, 2.2 s between requests per host, open sources only.

76 HOT rows, 62 properties (Rutherford 55 rows, Buncombe 14, Transylvania 3, Pickens 3, Ashe 1). 3 rows are not estate rows (a county buyout now owned by the county, a living disabled-veteran owner, a duplicate wildfire-feed row).

| Item | Result |
|---|---|
| Death proven (two sources or a vital/court record) | 0 of 73 estate rows. All unproven: one source (county roll names heirs/estate), no date of death anywhere. No open source gives a date of death tied to an address. |
| Roll still names heirs/estate today (NC OneMap, read today) | 68 of 72 parcels read; 4 no longer do (owner of record changed, needs a look) |
| Active same-name voter at the property (living-namesake conflict) | 2 rows |
| Probate file | 0 of 76 checked. NC eCourts Smart Search and SC Public Index are CAPTCHA/WAF walled; not touched |
| Current county tax balance | 17 read today (Buncombe 14, Transylvania 3). 59 unchecked: Rutherford 55 (live API returned 403 and was not retried; county's own file is dated 2/1/2026), Pickens 3 (no live lookup built), Ashe 1 |
| Of the 17 read today: 2+ completed delinquent years | 6 |
| 1 completed delinquent year | 4 |
| none (paid, or only the not-yet-due 2026 bill) | 7 |
| Deed of record pointer (assessor book/page/date, NC OneMap, read today) | 72 read. 4 unchecked (Pickens 3, Ashe 1). This is the assessor's pointer, not the recorded deed; register images not opened |
| Open mortgage | 0 confirmed. 53 unknown (name-only candidates), 23 never swept. Nothing is recorded as "no mortgage" |
| Adverse lien | 44 searched, none found (name index, window limited); 9 unknown; 23 never swept |
| Contact candidates | 70 rows carry a roll mailing address or care-of name; 27 carry a voter-file phone (candidate only, no DNC scrub, none verified living). 0 verified living contacts. Nobody contacted |
| Flags | 1 sale deadline passed (Ashe upset bid, 2026-10-15), 1 parcel now county-owned |

Bottom line: after this pass no HOT row is proven dead, none has a probate file found, and tax is current-confirmed on 17 of 76. The walls (probate, Rutherford tax API) are the blockers, not data volume.
