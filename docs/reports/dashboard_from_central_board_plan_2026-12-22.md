# Plan: publish the dashboard from the central board (2026-12-22)

Plan only. Nothing here is built or changed. It follows the proposal at the end of `vm1_board_db_cutover_status_2026-12-21.md`.

## The problem

board.highwaymarketing.co is built every hour on VM1 from VM1's own board: 990,233 rows. The central board on the Mac has 1,009,099 rows and receives every machine's saves. Nothing flows from the central board to VM1, so the site is missing 18,866 rows and every save made on the Mac or VM3. To hide that, VM1 runs lanes whose only purpose is to redo work the central board already has (comps is the clear case).

## The design

VM1 keeps building and serving the site. It builds from a copy of the central board's files instead of its own database.

| Question | Answer |
|---|---|
| What is copied | The central board's exported row files: `docs/listings_part_*.json.gz` (82 files, 552 MB today) and `docs/board.manifest.json`. The slim and detail files are not needed: the index build reads rows through `iter_board_rows`, which already leaves the lazy detail out |
| What copies it | A new step on the central host, run right after each board export. While the export still holds the board lock it takes an instant local snapshot of the files (hardlinks), then releases the lock and sends the snapshot with rsync over the SSH key the VM sync already uses |
| Where it lands | `/home/opc/central_board/incoming/` on VM1. The step then checks it there (file count and sizes against the manifest, row total) and renames it to `/home/opc/central_board/docs`. The site never sees a half-copied set, and a failed copy leaves the previous one in place |
| How often | After every export. The export loop runs every 2 hours and holds the lock for about 6 minutes, so 2 hours is the natural pace. VM1's hourly dashboard job picks the copy up within the hour. Worst case the site is about 3 hours behind the central board |
| Disk on VM1 | 1.1 GB (the live copy plus the incoming one during a swap). VM1 has about 8 GB free. The 9.1 GB index is built in RAM as it is today, so nothing else grows |
| Change to the dashboard job | `vm1_dashboard_publish.sh` builds from `/home/opc/central_board` with `BOARD_DB` unset, and checks the rows it read against the manifest total instead of VM1's database count. One switch at the top of the script selects the source, so going back is one line |
| DNS, web server, API | No change |

## What stops being needed on VM1

Each VM1 lane does up to two jobs: it fills VM1's board for the site, and it sends its saves to the central board through the export files. After this change only the second job matters.

| VM1 lane | After the change |
|---|---|
| Comps sweep | Redundant. The central board already has comps for nearly every row VM1 looks up. Stop it, or point it at counties the Mac has not reached |
| Mecklenburg GIS attributes | Redundant. Every Mecklenburg row has been queried; the lane is resting |
| Greenville tax | Finished its backlog on 12/22; nothing left either way |
| Deed-chain backfill, GIS attributes (its half of the rows), York tax, Mecklenburg tax, Mecklenburg code enforcement, verification sweep | Still useful, but only through the export files that the Mac merges |
| Replaying the central board's saves into VM1's database | Never needs to be built |

One limit remains and is not solved here. VM1's lanes pick their work from VM1's own board, which never receives new rows, so the 18,866 newer rows are never worked on VM1. Refreshing VM1's working board from the central copy is a separate, later step.

## Risks

1. **The central host is a laptop.** If it sleeps, the site goes stale without any error. The site should show the copy's time, and an alert should fire when the copy is more than 6 hours old.
2. **VM1's disk is 96% full.** The copy needs 1.1 GB. The check-then-rename step means a copy that does not fit is discarded and the site keeps the previous one.
3. **Upload size.** 552 MB every 2 hours, about 6.6 GB a day. Most row files change on every export, so rsync saves little.
4. **Index row count.** The index holds 853,160 of VM1's 990,233 rows today (its own filter). The count will change when the source changes; compare before and after once, by hand.

## Steps

1. Write the push step for the central host and run it once by hand. Confirm the file count, sizes and row total on VM1.
2. On VM1, build an index from the copy into RAM without touching the live one. Compare row counts and spot-check 20 rows against the central board.
3. Add the source switch to `vm1_dashboard_publish.sh`, flip it, and watch two hourly runs.
4. Hook the push step into the export loop. Add the freshness line and the staleness alert.
5. Stop VM1's comps sweep. Review the other VM1 lanes against the table above.

About half a day of work, most of it steps 1 and 2. Rollback at any point is the one-line switch back to `BOARD_DB`.

## Alternative considered

VM1 could fetch the row files from GitHub instead of receiving a push; the board is committed there every 4 hours. That removes the SSH push but doubles the delay, and git transfers hang on the VMs, so it would have to be a file-by-file download. Keep it as the fallback if the push proves unreliable.
