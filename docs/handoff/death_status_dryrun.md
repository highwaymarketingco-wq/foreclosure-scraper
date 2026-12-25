# Death status (proven alive / proven dead / unproven): dry run

Task t_e0945787. Rule: `docs/DPA_LEAD_RULES.md` section 3, rules 1 and 2. Three states, every source listed with date and date of birth, "proven dead" = 2+ independent sources or one vital or court record, name-only match never counts. No default to alive or dead.

Dry run only. `board.db` opened `mode=ro`, rows read by id, no board write, no network call, no names or addresses here. Script `scripts/death_status_dryrun.py` (runs in about 50 s, low memory). Output (not committed): `data/death_status_dryrun.jsonl` (one line per row: `id`, `dedupe_key`, state, county, `proposed_status`, `independent_sources`, `date_of_death`, `sources[]` with source / date / dob / link / counted, `flags`) and `data/death_status_dryrun_summary.json` (counts and per-county split).

## Scope

19,397 HOT/WARM estate rows (NC 16,773, SC 2,624), 19,049 distinct `dedupe_key`s. Candidate ids come from `tmp/gaps.db` (HOT/WARM list of today 17:17, 70,674 rows). Estate row = owner line names a death (estate of / heirs / deceased), or the county heir sweep flagged it, or an estate/probate listing type, or a probate case number on the row.

## Result

| Proposed status | Rows |
|---|---|
| proven_dead | **58** |
| proven_alive | **0** |
| unproven | **19,339** |

- proven_dead = 29 with a probate case on file plus the roll naming a death (2 sources), 29 with a probate case alone (1 court record). By county: Newberry SC 28, Lexington SC 14, Greenwood SC 10, McDowell NC 3, Carteret NC 2, Pickens SC 1.
- **Date of death exists on 1 of the 58.** The other 57 are flagged `no_date_of_death`. No date of birth anywhere on the proven rows.
- unproven: 19,229 rows rest on one source (the county roll naming a death, no date, no DOB). 139 have no counted source at all (probate hit matched on name only, 15, or an estate-lead tag with no readable roll text).
- 342 unproven rows carry `conflict_active_voter_same_name_and_address`: an ACTIVE NC voter with the same first and last name is registered at the row's own situs (345 rows have such a hit). Likely a living namesake or heir at the address, or a stale "heirs" roll line. Not evidence of life by the two-source standard, so they stay unproven and should be looked at before any call.
- proven_alive is zero by design: the only alive evidence available is one voter registration (no DOB, only birth year), which is below the two-source bar.

## Sources used and why

| Source | Status | Notes |
|---|---|---|
| County roll naming a death / county heir sweep | used, counted | Parcel-bound. Proves a death was reported, not the date. |
| Probate case on the row (NC estate file number, SC ES case number) | used, counted only if the decedent's first and last name are on the owner line of the same parcel | 15 rows matched only by name, recorded as `name_only`, not counted. Case data was already on the board; nothing was re-fetched, and no walled portal (eCourts, Lexington estate token flow) was touched. |
| NC State Board of Elections statewide voter file (open download, on disk, Dec 6) | used for alive/conflict only | **The 469,141 REMOVED/DECEASED records have a blank residence and mailing address in the public file.** They cannot be tied to a property by address, so deceased-voter matches would be name-only and are not evidence. 0 rows upgraded from it. |
| Obituaries | excluded by owner policy | 2 estate rows carry an obituary field; flagged, not used. |
| SC | no open voter or death file | 2,624 SC rows flagged `no_open_sc_voter_or_death_file`; SC evidence is roll + probate only. |

## What this tells us

1. Almost nothing on the board proves a date of death. Only SC probate notices and a few NC notices carry one, and only 1 of those rows is on HOT/WARM.
2. The free public records that would give death and date (NC register of deeds death index, SC DHEC records, NC eCourts estate files) are either per-name searches that need a name-only first step, or walled. A bulk open source with address and date of death was not found. The one candidate, the NC voter file, redacts exactly the fields we need.
3. 2,460 NC rows have no situs address, so no address-linked check could run for them.

## Before any apply

- The status is a proposal; there is no board field for it yet. An apply step needs a schema decision (a `death_status` object with source list) and the board lock via `scripts/with_board_lock.sh`; not written.
- Candidate set is the 17:17 HOT/WARM snapshot; rows that became HOT/WARM later are missing. `row_id` is unique; 348 `dedupe_key`s are shared across rows, so apply by `id` and confirm the key.
- The 29 court-only proven rows rest on a probate index row tied to the parcel by the decedent's name on the roll owner line, not by date of birth. Treat as "proven dead, identity by owner-of-record", one hop weaker than DOB.
