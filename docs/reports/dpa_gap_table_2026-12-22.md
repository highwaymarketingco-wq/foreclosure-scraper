# DPA lead rules against the code and the board: gap table (2026-12-22)

Rules: `docs/DPA_LEAD_RULES.md` (read in full, Parts 1 to 7) and `docs/DPA_OPERATING_PLAYBOOK.md`
(read in full). Board: the Mac's central board, 1,009,100 rows, read in one streaming pass of
the database (compact record per row; no full load, no writes). Tiers at the time: 125 HOT,
83,885 WARM, 662,400 COLD, 262,690 unscored (260,706 of those are the two held tax sources).
Counts are rows, not parcels. "Completed years" is `enrichment_tax_owed.tax_year_status`
(levy years past their delinquent date and unpaid, from `tax_calendar`).

**[attorney]** marks a choice that depends on NC or SC law (rules Part 6).

## The table

| # | Rule (Part 7) | What the code does today | Rows affected |
|---|---|---|---|
| 1 | One delinquent year does not qualify; 2 to 4 scores highest; 5+ is a caution | A tax signal is worth 20 points whatever the years (`distress_score.py:309`, `:328`). One completed year scores the same as three. The only year rule is a WARM floor at 2+ years and $7,000+ (`enrichment_tax_owed.py:583-605`, `distress_score.py:1250-1291`). The intake guard only withholds a bill not yet due (`tax_ingest_guard.py:80`). | Tax rows with no death or foreclosure signal, WARM or HOT: **36,086 at 1 year**, 5,742 at 2 to 4, 3,473 at 5+, 8,245 years unknown, 33 not late yet. COLD: 93,088 / 12,883 / 7,780 / 24,341 / 839. **[attorney]** for the year threshold |
| 2 | Store years and arrears separately; arrears that eat the equity disqualify | Both are stored (`raw.tax_owed.years_delinquent`, `.balance`). Nothing compares arrears with value. | 621,371 rows carry no year at all; 206,740 rest on a single stated year |
| 3 | Tax suit, sold lien or sale date ranks above plain delinquency | A scheduled tax sale is 30 points against 20 (`distress_score.py:308`); a tax-sale row with no upcoming date drops to 20 (`:328`). No tax-suit signal exists. | 43 rows have a tax sale date still ahead. **[attorney]** for what counts as "suit filed" in each state |
| 4 | As-is value only; haircut assessed value 60 to 80% | The deal verdict uses as-is (`valuation/grading.py`, `raw.calc.as_is_value`). The equity band the scorer and the HOT rule use is still ARV minus payoff (`grading.py:350-352`, `:745`; `distress_score.py:1405`). As-is is the county value with no haircut. | 93,127 scored rows carry an ARV-based equity band: all 125 HOT, 25,327 WARM. "Evidenced" on only 851 of those WARM rows |
| 5 | Value floor, about $80 to 90K; never a $30K parcel | None. | WARM: 17,789 under $30K, 10,485 at $30 to 80K, 15,742 at $80K+, 39,869 with no as-is value. HOT: 38 / 18 / 56 / 13 |
| 6 | Spread test, $50K (strict $100K) | None. | See the flag below |
| 7 | Equity per heir | Not computed. Heir count is published (`call_ready.py:459-472`). | 57 rows have 2 to 15 heirs on file |
| 8 | More than 15 owners is a stop; 1 to 3 preferred | No stop. | Not measurable: no per-owner roster |
| 9 | Living, occupying owner with clear title is not a lead | No occupancy field anywhere (playbook Part 3, facts 9 and 10). Tax alone reaches WARM through the absentee or score route (`distress_score.py:1212`). | Strictly tax-only rows (tax and its own debt, nothing else) at WARM: 30,245 |
| 10 | Death needs two sources tied to the deed-holder | `death_fact` separates record-level from weak kinds (`call_ready.py:362-436`); the scorer credits an estate or probate signal from one source at 20 points (`distress_score.py:313-317`). | 34,340 rows have a record-level death and a known probate status |
| 11 | Deceased-owner leads need no deed out and probate status | `conveyed_after_death` exists (`call_ready.py:740`) and blocks the call lane; the scorer does not read it. | Same 34,340, already net of that test |
| 12 | Liens, code, bankruptcy, divorce, vacancy, jail must not qualify alone | Each is a scored signal in its own right (`distress_score.py:319-357`, `:445`). | Rows with a modifier and no tax, death or foreclosure signal: **7,391 WARM, 4 HOT**, 74,146 COLD. WARM by kind: code 4,400, lien 2,867, vacancy 458, jail 309, bankruptcy 36, divorce 25 |
| 13 | Do not score by number of stacked categories | The score is one weight per category, summed (`distress_score.py:1623`), and the tier rule starts from the category count: 2+ categories is WARM, and HOT requires it (`:1191-1213`). | HOT: 100% at 2+ categories by rule. WARM: 55,209 at one category, 28,676 at two or more. Mean score 28, 35, 46 at one, two, three categories |
| 14 | Same-name lien hits are unverified until matched | Name-joined rows are marked and capped below HOT in places (`distress_score.py` `_resolved_by_name`, `NJ` evidence). A name-only prison match still adds 8 points. | The state lien-registry rows (held) and 1,126 rows whose tier needs a name-only match (held) |
| 15 | Occupancy as a ranking field | Absentee and out-of-state add 8 and 4 (`distress_score.py:1660-1662`). No occupied or heir-occupied field. | Not measurable |
| 16 | Active bankruptcy is a stop, not a lead | A stay in force is read (`distress_score.py:993`) and gates bidder lanes; `bankruptcy` is also an 18-point signal (`:319`). | 161 scored rows carry the bankruptcy signal; 36 WARM on a modifier alone |
| 17 | Age out stale rows | Paid tax: 30-day verdict, then the signal returns (patch written, not applied). Dropped by source: counted in runs, frozen since October. Sale passed: handled. | About 4,800 WARM rows on VM1 with an expired paid verdict; 118,600 tagged rows on VM1. **[attorney]** for the windows |
| 18 | Tag state-dependent rules | Tax due dates are in one table by state (`tax_calendar.py:92`, `:123`). Sale grace and redemption are constants in the scorer (`distress_score.py:379`). | n/a |

## The questions asked directly

- **Does one completed late year score the same as three?** Yes: 20 points each. The rules say it
  should not qualify at all (2.1), 2 to 4 years should rank highest, and 5+ is a caution.
- **Rows qualified by one tax year only:** 36,086 at WARM or HOT against 9,215 with 2 or more.
- **Modifier alone:** 7,395 at WARM or HOT.
- **Under $80K as-is:** 28,274 WARM and 56 of 125 HOT; another 39,869 WARM have no value at all.
- **Score from stacking:** the whole score is per-category weights, and HOT cannot be reached
  without two categories.
- **Equity on ARV:** every equity band on the board.

## Proposed "DPA qualified" flag (not applied)

One provable story, plus the value floor and the spread test. As measured:

| Step | Rows |
|---|---|
| A story on file, not dropped by its source, no bankruptcy signal | 60,265 |
| - deceased owner, record-level, probate status known (call lanes B and C) | 34,340 |
| - tax, 2+ completed years, not found paid | 27,221 |
| - 2 to 15 heirs on file | 57 |
| - tax sale date set and still ahead | 43 |
| of those, no as-is value on the row | 41,325 |
| of those, as-is under $80K | 12,540 |
| as-is $80K or more | 6,400 |
| and spread of $50K or more | **5,775** |
| and spread of $100K or more | 2,919 |

Spread here is resale at 87.5% of as-is, less a purchase at 30%, less the tax balance on the
row. No other liens are netted and the as-is figure has no haircut, so it is generous.

Where the 5,775 sit today: 40 HOT, 2,735 WARM, 2,995 COLD. So 85 of the 125 HOT rows would
not carry the flag, and about half the rows that would are ranked COLD.

By county (116 counties; top 25): Forsyth 539, Orange 387, Lincoln 300, Beaufort 268,
Guilford 224, Rutherford 221, Pitt 206, Transylvania 180, Buncombe 177, Henderson 154,
Madison 149, Martin 145, Hyde 131, Caswell 130, Warren 126, Ashe 119, Halifax 104,
Greenville SC 99, Pamlico 84, Mecklenburg 72, Wilson 69, Spartanburg SC 67, Northampton 66,
Lee 65, Charleston SC 64.

Limits of the count:

- The largest loss is missing value: 41,325 rows with a story have no as-is figure.
- "Fractured ownership" is barely measurable: only 57 rows have a usable heir count.
- A tax suit cannot be seen at all; only a set sale date.
- Occupancy, the 15-owner stop and equity per heir are not in the data.

**[attorney]** before any of it is encoded: the 2-year threshold in NC and SC; when a tax sale
ends the owner's rights (upset bid in NC, redemption in SC); whether probate status "known"
should mean no probate, or any status; the freshness windows.

## What the rules already answer in the three pending owner decisions

| Decision | What the rules say | Left for the owner |
|---|---|---|
| Prison or jail match needs a second field | Settled. Match on more than the name: date of birth or address tie (Part 4; Part 7 item 14). Jail is also only a modifier, never a qualifier (2.15; item 12). | Nothing on the principle. Which second field we can actually get is a data question |
| Divorce: after acquisition, and how far back | Divorce is a title event, not a source; it matters when both ex-spouses are still on title (2.8). So "after acquisition" follows from the rule, and divorce should not qualify a row alone (item 12). | The look-back window: the material gives none |
| Relabel current-year tax rows | Settled that they are not leads: skip year one (2.1; Part 3). The same applies to rows one completed year late, a far larger group than the two held sources. | Whether to keep such rows on the board under another type or leave them off. **[attorney]** for the year count |

**The HOT reading.** I judged HOT rows by whether stored evidence contradicted their signals.
The rules ask something else: one provable story, value, spread. By that test 40 of the Mac's
125 HOT rows qualify. 56 are under $80K as-is, and 15 of the 27 tax-only HOT rows are one
year late.
