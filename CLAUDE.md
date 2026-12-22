# foreclosure-scraper — read this first

Free, public-only motivated-seller lead engine. 18-county NC + SC footprint.
Publishes `docs/listings.json(.gz)` to a GitHub Pages dashboard.

**Start every session by reading [`docs/HANDOFF.md`](docs/HANDOFF.md).** It is the
current state of play and is kept up to date deliberately so a cold session does
not have to rediscover anything. This file is only the map.

## Why this exists, and the spec — check these before judging any data

This board feeds a distressed-property acquisition business run on Logan
Fullmer's DPA method (book "Distressed Property Secrets", the bootcamps and the
"Dirty Deeds" podcast). The owner has had all of it read in full. Do not
rediscover what it already says.

- **Before deciding whether a source, signal, row or score is right, read
  [`docs/DPA_LEAD_RULES.md`](docs/DPA_LEAD_RULES.md) (what counts as a lead, by
  distress type) and [`docs/DPA_OPERATING_PLAYBOOK.md`](docs/DPA_OPERATING_PLAYBOOK.md)
  (triage checkpoints, call facts, routing).** Cite the rule in your finding.
  Raw material: `~/Desktop/Desktop - SMBTeam’s MacBook Air/DPA_Materials/`.
- Rules that have already been broken once: a tax lead is an owner **2 to 3 or
  more completed delinquent years** behind, never a current-year bill that is
  not yet due; value is **as-is, never ARV**; heirship and title problems are
  where most deals are; a name-only match is not evidence about a person.
- **Before starting any investigation or backfill, run
  `scripts/check_done_ledger.py "<topic>"` and read `docs/DONE_LEDGER.md`.**
  If it was done or ruled out, say so and stop. Add a ledger line when you
  finish or rule something out.
- A row on the board is a claim someone may act on. Accuracy beats volume:
  a source that cannot be verified is labelled as such, not counted as a lead.

## Hard constraints — these are not negotiable

- **FREE only.** No paid services. Free techniques that run a page's own
  JavaScript are permitted: headless browser rendering, fingerprint
  impersonation (`curl_cffi`).
- **The compliance line (updated 2026-11-09 by operator direction — supersedes
  the 2026-09-20 wording):** a `robots.txt` `Disallow` is **not** a wall;
  fetch politely. The operator has explicitly authorized: solving CAPTCHAs
  (reCAPTCHA audio via Groq Whisper, AWS-WAF via Tyler token flow,
  Cloudflare via patchright stealth browser), using credentials stored in
  `.env` and `.secrets/` to log in to walled sources, and defeating WAF/bot
  challenges on any source where it is technically possible at zero cost.
  Free-only policy still applies (no paid data brokers, no other paid
  services), with TWO owner-approved exceptions:
  (1) **2Captcha** (approved 2026-12-20, confirmed 2026-12-22): the existing
  integration (`enrichment_2captcha.py`, commit de2a47ea5) stays. Do not
  revert it or report it as a violation.
  (2) **The owner's own proxy subscription** (approved 2026-12-22): it may be
  used where a source blocks our addresses, and paired with 2Captcha when a
  source needs both.
  Both are for walled public-record sources only, at polite pace, and are run
  in the Hermes CAPTCHA lane, not by ordinary Claude sessions. No other paid
  solver, proxy or broker (CapSolver, etc.) without the owner's say, and say
  what a new use will cost before starting it. The old Rule 3
  ("no logins the robot holds") is superseded: the robot MAY use operator
  credentials from `.env`/`.secrets/` to log in and automate collection from
  sources where the operator holds an account.
- **One board writer at a time, and it is enforced.** `write_artifact` refuses
  unless the process holds the board lock: run a writer with
  `scripts/with_board_lock.sh <name> -- <command>`. Any script that writes the
  board must load through `web_artifact.load_board()`, or it wipes the
  vision/comps/cama sidecars. See `docs/HANDOFF.md` and `docs/OPERATIONS.md`.
- **Never ask the user for credentials or API keys in chat.** Put them in
  `.env` instead.
- New-source hunting targets the **core footprint**: Western NC + Upstate SC.
  Coastal is out of scope unless a reader already covers it for free.
- No em dashes and no AI verbiage in client-facing deliverables.

## The failure mode this codebase actually has

**Silent success.** Nearly every real defect found here returned HTTP 200 and
green tests while being wrong: a 404 with a 16-byte body read as "no records", a
2,000-row response that was the head of an index rather than a filtered window, a
party list capped at exactly 1000 that looked like a count.

So: **never accept a status code as evidence.** Check that a response contains
the thing you asked for, and assert the shape in a test. When a number looks
round (1000, 2000), assume it is a cap until proven otherwise.

## Layout

| path | what |
|---|---|
| `src/foreclosure_scraper/scrapers/` | sources, auto-discovered by `_registry.py` |
| `src/foreclosure_scraper/enrichment_*.py` | enrichers |
| `src/foreclosure_scraper/web_artifact.py` | board read/write — `load_board()` |
| `scripts/` | operator tools, registry builders, self-checks |
| `docs/` | 43 files; `HANDOFF.md` is the index |

## Commands

```bash
.venv/bin/python -m pytest -q
```

```bash
.venv/bin/python scripts/board_selfcheck.py
```

```bash
.venv/bin/python scripts/recompute_valuation.py
```

Never run `regenerate_dashboard.py` to fix valuations — it is a ~13-hour network
re-enrichment. `recompute_valuation.py` does it offline in 40 seconds.

## Keeping context cheap

Tool output is the main cost driver in a session, because every turn re-sends
all of it. Print counts and samples, never whole pages or files. When a session
gets long, update `docs/HANDOFF.md` and start a new one.
