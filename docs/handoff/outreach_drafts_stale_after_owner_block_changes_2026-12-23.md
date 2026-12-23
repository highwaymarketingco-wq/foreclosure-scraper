# Outreach drafts must be regenerated after an owner block changes (2026-12-23)

`raw.outreach` (owner, mailing address, letter / email / text drafts; written by
`src/foreclosure_scraper/outreach.py`) is built once from the row's owner blocks and is not
rebuilt when those blocks later change, are withheld, or are replaced.

Found on the 639 Asheville short-term-rental permit rows (Mac board, 2026-12-23):
- 535 rows carry a letter draft; 426 of them name an owner other than the row's owner.
- 88 copy the older parcel-lookup block (`raw.gis`), which differs from the current county
  parcel record on 249 rows.
- 8 copy a skip-trace block, since withheld as another property's record.
- 330 name an owner found nowhere on the row today (drafts from an earlier state of the row).

Nothing mails or sends these drafts, and no export reads the letter text, so they were left
as they are. Before any use of `raw.outreach` (mail merge, dashboard display, export):
regenerate the block for every row whose `owner_mailing`, `skip_trace`, `gis` or `owner_name`
changed since the draft was written, and for the 53 rows in
`data/undo/permit_rows_wrong_property_blocks_undo_mac_2026-12-23.json`.

Order `outreach.py` reads the name in: owner mailing, the row's owner, skip-trace, defendant.
