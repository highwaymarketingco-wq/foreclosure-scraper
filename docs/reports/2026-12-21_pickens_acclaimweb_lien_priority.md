# Pickens SC lien_priority via Harris AcclaimWeb (task t_69036773)

Dry run. No board write, no board load, no crontab change, no push. Raw per-owner results:
`docs/reports/2026-12-21_pickens_acclaim_probe.json`.

## Answer

Yes. Mortgage and lien instruments can be searched by name on `https://www.pickensscrod.us/AcclaimWeb`
for a 20-row sample. The task premise that there is a CAPTCHA gate is wrong: the "gate" is an accuracy
disclaimer that takes one form POST (`disclaimer=true`). No CAPTCHA, login or token was hit. The
2Captcha lane was not needed and **cost per row is $0.00** (about 10 s of wall time per owner).

The reader already exists and is live-wired: `rod/acclaim_names.py` (`FORECLOSURE_SC_ACCLAIM_ROD`, on
by default, registered in `enrichment_generic_rod.py` for Pickens). So gap #2 is not "build an adapter".
The gap matrix text "sourced-not-built" is stale. The remaining question is why the 607 rows lack
`raw.lien_priority`; this probe did not investigate that (see Not done).

## What I checked first

- `git log`: no Pickens AcclaimWeb commits in the recent 15.
- `docs/HANDOFF.md`, `docs/blocked_sources_forensic.md`, `docs/gap_ledger.md`, `docs/OWNER_MANUAL_LANES.md`,
  `docs/audit_2026-10-11_rod_recheck.md`, `docs/road_to_100_alternates_rod_tax.md`, `docs/reports/*` (incl.
  `2026-12-21_captcha_walled_inventory.md`): Pickens AcclaimWeb is recorded as index free, document images
  paywalled, consideration omitted from the JSON. Reader first live-checked 2026-10-07.
- Kanban tasks listed in context: none concern Pickens or AcclaimWeb.
- Gap list `gap_list_2026-12-21.csv`: Pickens `lien_priority` 607 rows, 0 filled, "sourced-not-built".

Already ruled out, not repeated: image PDFs and sale price (consideration is not in the grid payload).

## Sample and method

Input: the 19 distinct defendants in `docs/handoff/stealth_leads/counties_sc.pickens_master_in_equity.000.jsonl`
(the file has 21 rows; 2 had no defendant or were duplicates, so 19 not 20). These are Pickens foreclosure
defendants, so a fair proxy for the 607 rows but not the same rows. I did not stream the board.
Called `acclaim_names._search_sync('SC','Pickens', name, 50)` per owner, live, 2026-12-21.

## Numbers (19 owners)

| Measure | Result |
|---|---|
| Errors / exceptions | 0 |
| Owners with any indexed instrument | 16 / 19 (84%) |
| Owners with a MORTGAGE instrument | 14 / 19 (74%) |
| Owners with a mortgage with more mortgages than satisfactions (name-level, 7 apparently open) | 7 / 19 (37%) |
| Owners with a SC tax lien instrument | 3 / 19 (16%) |
| Owners with another lien (LIEN, HOMEOWNERS LIEN) | 1 / 19 |
| Instruments returned | 97, each with doc type, record date, book/page, legal text |
| Instruments with a dollar amount | 0 / 97 |
| Time per owner | avg 9.9 s (6.6 to 11.3), total 188 s |
| Cost per owner | $0 |

The 3 empty owners (TODD HOBBS, JS INVESTMENT HOLDINGS LLC, KALEIGH DOMBROSKI): I confirmed by hand only
that "HOBBS TODD" returns "no names found" on the register itself. The other two were not independently
checked.

## What did not work / caveats

1. **Name order matters, silently.** The register indexes `LAST FIRST`. My first run fed `FIRST LAST` and
   got 0 docs for 15 of 18 owners with no error. After flipping to `LAST FIRST` the same register gave docs
   for 16. Whatever feeds `search_by_name` must pass assessor-style `LAST FIRST`. Foreclosure-notice
   defendant names are `FIRST LAST`, so rows keyed on defendant need the flip (done in my probe with a
   crude rule; the production path uses `owner_name`, not checked here).
2. **No dollar amounts.** `lien_priority` can be computed as an order (record date, book/page, doc type),
   not as a $ stack. Principal still needs the image, which is paywalled (previously ruled out).
3. **Satisfaction matching is by count, not by book/page link.** "7 apparently open" is an estimate. Some
   satisfactions reference the mortgage book/page in `Comments` ("MTG 6489/241"), so a proper link is
   feasible but not built here.
4. Name search over-matches common names (SHIVERS JOHN K: 27 docs; some may be other people). The adapter's
   `name_fit` filter limits this; accuracy was not audited.
5. Sample is 19 foreclosure defendants, not a random 607-row draw. Fill rates for ordinary owners may be lower.

## Not done

- Did not run the enricher against the 607 board rows, and did not find why they are unfilled. Cause may be
  the name-order issue above, the `has_rod` gate in `scripts/gap_matrix.py` (lien_priority applies only to
  rows with a register pull), or the enrichment not having been run for Pickens. Next step, if wanted:
  run `scripts/run_scoped_scrapers.py`-style dry run of `enrichment_generic_rod` on 20 real Pickens board
  rows and read the owner_name format.
- Estimated full-run cost: 607 owners x ~10 s = about 1.7 hours sequential, $0, no CAPTCHA.
