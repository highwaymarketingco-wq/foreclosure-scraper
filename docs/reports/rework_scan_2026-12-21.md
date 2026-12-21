# Rework scan, 2026-12-21

Compares today's running loops, the last 30 days of commits and the Hermes kanban against `docs/DONE_LEDGER.md`. Re-run with `.venv/bin/python scripts/build_done_ledger.py --rework`.

Two grades. "Confirmed" comes from logs read in `fleet_audit_2026-12-21.md`. "Candidate" comes from matching county and subject in the ledger; each needs its evidence read before anyone acts, because a second piece of work on the same county and subject can be a legitimate follow-up.

## Being redone right now

| What | Evidence | Grade |
|---|---|---|
| GIS attributes, board-wide, on VM1 and VM3 at once | 28,638 rows patched by both machines 12/15 to 12/21 | Confirmed |
| Comps, same county list on VM1 and VM3; Greenville also on Mac via VM2 | `run_comps_sweep.sh` on both; commit 1b5f2ecf5 (12/17) put Greenville first on the sweep while the Mac loop works Greenville | Confirmed |
| Wake NC rollback_exposure lane started today (VM2 to Mac) | Gap matrix has Wake rollback_exposure at 100% of target on 12/17 and 12/21 (16,857 of 16,857); memory `project_wake_rollback_exposure_landed_2026-10-22` | Candidate: the lane counts 5,806 rows without the field, the matrix counts every applicable row as checked. One of the two definitions is wrong for this purpose |
| Rowan NC multiyear tax lane started today (VM3) | Commits 88bdb1731, a8a3d7593, 40ee0afc3 (11/12: 5,555 then 2,770 rows); matrix has Rowan multi_year_delinquent_tax at 100% of target (5,726 of 5,726) | Candidate: 564 rows are new since 12/17, the rest were already credited |
| Incarceration SC and NC, BOP, Gaston ROD on the Mac | Same 10, 10, 18 and 0 rows every pass since 12/17 to 12/19 | Confirmed |
| tax_aging and qpaybill on VM3 | Same 4 rows on 175 passes; 0 of 6 on 150 passes | Confirmed |
| Greenville tax on VM1 | Same 4,500 rows re-queried for 2.5 days while saves failed | Confirmed |

## Done more than once in the last 30 days (candidates)

| What | Evidence |
|---|---|
| Brunswick NC liens result-aggregation bug | Hermes t_0e3d3a53 and t_86d2fd59 (12/6), t_de3492aa or t_68c8944b (12/7, "narrow re-try"), t_2568fecc (12/9, re-verify wall), t_85b216b2 (12/10, fix again); commit e3d892081 (12/2) |
| Columbus NC tax Turnstile | Hermes t_a57a9645 (11/30 build), t_c4476a3b and t_b34dc2fb (12/4, same title), t_e65274cc (12/14); commits 78f90c9d5 (12/4), 5245863d2 (12/15) |
| York SC tax portal wall | Memory 11/16 (wall beaten, data ceiling found), memory 12/2 (research complete), then Hermes t_d5fe2bdc (12/8, "crack the bot-wall") |
| Catalis/Avalon WAF | Memory 11/29 (wall), 12/2 Aiken reconfirmed, 12/3 Chester and Hampton confirmed, Hermes 12/8 "defeat" task, memory 12/8, Hermes 12/17 re-verify for Dorchester/Georgetown (blocked) |
| Greene NC tax | Memory 12/3 (Munis wall reconfirmed), then Hermes t_60d6c1e8 (12/9, build scraper) and commit c08289958 (12/15) |
| Currituck NC tax | Memory 12/3 (Munis WebForms dead end), then commits 5c142d8a6 and c9b666f83 (12/15) |
| Montgomery NC tax | Memory 12/2 (no source confirmed), then Hermes t_a1fbfb2b (12/9, research the same field) |
| Charleston SC ROD, CDP fingerprint versus network | Two Hermes tasks with the same title: t_e107459d, t_784c89b0 |
| gis_fill.py write-logic investigation | Two Hermes tasks with the same title: t_ed97f0cc, t_0da86991 |
| NC ROD liens aggregation fix | Two Hermes tasks with the same title: t_68c8944b, t_de3492aa |
| Greenville SC code_enforcement | Declined 11/16 (declined registry), commit f2f1da55e (12/3) touches it again |
| Richland SC marriage_license | Commit ffa587b2e (11/17) closed it, commit 8e50830a9 (12/3) works it again |

Not counted as rework: the SC Public Index rotation tasks (rounds of one job), the three-part "walled batch" tasks, and the 12/17 "re-verify with fresh eyes" tasks, which were deliberate re-checks.

Counts: 7 lanes redoing work now (5 confirmed, 2 candidates) and 12 candidates of work done more than once in 30 days.
