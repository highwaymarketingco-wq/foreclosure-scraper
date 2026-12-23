# Brock & Scott (72 rows saved to file) dry-run landing plan (t_d5bd276a). Nothing written.
Source file `data/brock_scott_full_2026-12-23.json`. Match detail per row: `dryrun_matches_2026-12-23.json`.
- **New: 6** (Onslow 227 Redberry Dr, McDowell 215 Fox Run Rd, Craven 401 Simmons St, Brunswick 5092 Lakewood Dr Sw, Pickens 108 Tallahatchie Trl, Pickens 1115 C Crestview Rd). Onslow and Craven are coastal; check scope before landing.
- **Existing: 66.** 65 by Listing.dedupe_key (address+zip, the same key rule the board uses), 1 by case_number within source law_firms.brock_scott. Existing rows are source law_firms.brock_scott (66); 1 key also hits a `national.distressed` row (address match).
- Binding: every one of the 72 has parcel_id null. All matches are by address key or case number, **none by name**; a case number is an exact court identifier. Address-only matches are the weaker class (66 of 66), so a patch should only fill sale date/time and case fields, not owner or parcel facts.
- Name-only held: 0.
- Plan: land the 6 new as appends; for the 66, refresh sale_date/sale_time/case_number only; do not touch the national.distressed row until its identity is checked.
