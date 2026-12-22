# Wrong "open code-enforcement case" tags: how many, since when, what was corrected

Written 2026-12-22, for the owner. Covers one lookup: the one that asks a city's public case
list whether a property has an open code-enforcement case (Charlotte, and 11 Wake County towns).

## Short version

The lookup put a neighbor's case on our property. It did this from October 29 until it was
fixed on December 21.

- It had written **7,189** "open case" tags.
- **589** were right.
- **At least 5,819 (81%)** were wrong.
- **771** cannot be checked either way (see the caveat below).
- 10 sit on rows that have no house number, so they could never be tied to a case.

Every tag has now been re-checked against the cities' full case lists and the board corrected.
The lookup is fixed, so it no longer writes this kind of tag.

## The numbers

Counts are of the board as it stood at 21:28 UTC on December 21, before any correction.
The city lists were downloaded in full at 01:17 UTC on December 22: Charlotte 2,959 new or open
cases, Wake County 274 cases from the last 90 days.

| | Charlotte | Wake County towns | Total |
|---|---:|---:|---:|
| "Open case" tags on the board | 7,102 | 87 | 7,189 |
| Right: the city lists an open case at that exact address | 589 | 0 | 589 |
| Wrong, proven from the city list: the case we stored is listed at a different address | 4,494 | 62 | 4,556 |
| Wrong, proven by duplication: one case was stamped on several addresses | 1,251 | 12 | 1,263 |
| Cannot be checked | 765 | 6 | 771 |
| Our row has no house number | 3 | 7 | 10 |

### Caveat: do not quote more than 5,819 as wrong

The cities publish only current cases. Charlotte lists cases that are new or still open; a
closed case drops off. Wake County lists the last 90 days. A tag written in October can point
at a case that has since left the list.

For 771 tags the stored case is no longer on any list and was not stamped on a second
address. There is no way to tell now whether that case was ours or a neighbor's. They may have
been right when written and simply aged out. **They are not counted as wrong.**

Of the tags that could be checked, about 9 in 10 were wrong, so most of the 771 probably were
too. That is an inference, not a count.

### How "proven" was decided

- **From the city list (4,556).** Each stored case carries its type and the second it was
  opened. That pair identifies one case: Charlotte's 2,959 cases have 2,958 distinct pairs. When
  that case is on the city's list today at another address, the tag was wrong. Example: 601 S
  Summit Av carried the case that belongs to 621 S Summit Av. The clearest one is Arendell
  Court in Fuquay Varina, where 14 houses all carried the same single case.
- **By duplication (1,263).** A case belongs to one address. Where the same case sat on several
  different house numbers and is no longer on the city's list, at most one of them could be
  right. The others are counted as wrong; one per case is left in "cannot be checked".

### Demolition orders

178 Charlotte properties were also marked "order to demolish". The city has 13 such orders in
total, and none of the 178 addresses has one. All 178 markers were wrong.

## Since when

| Written in | Charlotte | Wake County towns |
|---|---:|---:|
| October (all on Oct 29) | 1,192 | 87 |
| November (mostly Nov 11 to 20) | 5,875 | 0 |
| December (to Dec 21) | 35 | 0 |

Of the demolition markers, 177 were written in November and 1 in December.

## Wake County, by town

| Town | Tags | Proven wrong (list) | Case no longer on the county's list | No house number |
|---|---:|---:|---:|---:|
| Apex | 6 | 3 | 0 | 3 |
| Cary | 2 | 2 | 0 | 0 |
| Fuquay Varina | 15 | 15 | 0 | 0 |
| Garner | 3 | 3 | 0 | 0 |
| Knightdale | 4 | 2 | 1 | 1 |
| New Hill | 4 | 4 | 0 | 0 |
| Raleigh | 9 | 7 | 0 | 2 |
| Rolesville | 10 | 2 | 8 | 0 |
| Wendell | 19 | 15 | 3 | 1 |
| Youngsville | 5 | 0 | 5 | 0 |
| Zebulon | 10 | 9 | 1 | 0 |
| **Total** | **87** | **62** | **18** | **7** |

Of the 18 whose case is no longer listed, 12 are wrong by duplication and 6 cannot be checked.
None of the 87 was right.

## Why it happened

The lookup searched the city's list for one word of the street name, for example "SUMMIT", and
accepted any case within about 260 feet of our property. It never compared house numbers. On a
street with one open case, the neighbors got the tag too.

## What was corrected

**Wake County towns**, December 21, 23:07 UTC. All 87 tags: 79 changed to "no open case as of
this date", 8 removed because the row cannot be tied to any record.

**Charlotte**, December 22, 01:44 and 01:58 UTC. By then the fixed lookup had been running for
four hours and the board held 7,205 Charlotte tags. Each was checked against the city's full
list:

| Result | Tags |
|---|---:|
| Changed to "no open case as of this date" | 6,518 |
| Kept: the city lists an open case at that address | 549 |
| Removed: the row cannot be tied to a record | 4 |
| Left as they are | 134 |

The 134 left alone sit on 40 parcels that hold several addresses, mostly apartment complexes.
The city does list an open case on each of those parcels, at one of the addresses. Our rows for
one parcel share a single record key, so they cannot be corrected one address at a time.

**Demolition markers.** All 178 wrong markers were removed. The 13 addresses that do have an
order to demolish now carry the marker. No other "condemned" flag was changed: none of the 178
rows had one.

**Other copies of the board.** The same corrections were applied on the second working machine
(VM3): its tags from this lookup went from 7,154 to 683 (the 549 confirmed tags and the 134 on shared parcels). For the central board they were
written out as three correction files, with removals marked explicitly so they are not lost in
the merge:

| File | Corrections | Of which removals |
|---|---:|---:|
| `1797894452_cc47d977.json` (Wake) | 87 | 8 |
| `1797903847_ce8771a1.json` (Charlotte) | 7,036 | 4 |
| `1797904616_716f101e.json` (Charlotte, shared parcels) | 14 | 0 |

I have not checked that the central board has taken them in. That check belongs to the sync
that reads those files.

## What changed in the lookup

- A tag now needs the same house number and the same street name as the city's record. A row
  without a house number is left untagged and recorded as unanswerable.
- It now asks the city for the house number as well as the street word. Before, on a long
  street the right house could sit past the first 10 results. Tested against Charlotte's full
  list: of 754 board addresses with a real case, the old question could miss 137; the new one
  finds all 754.
- The checker that audits these tags follows the same address rule.

## Still open

- **165 Charlotte addresses have a real open case and no tag yet.** The regular Charlotte run
  will add them as it reaches those rows.
- **134 tags on 40 multi-address parcels** are unchanged, as above.
- **771 tags could not be checked.** They were corrected like the others, because no city
  list shows a case at those addresses today. Whether they were right when written stays
  unknown.
- **The checker still searches by street word only.** It cannot confirm a wrong address, but on
  a long street it can answer "unconfirmed" where the lookup itself would now find the case.
  Changing it means re-recording its test data.
