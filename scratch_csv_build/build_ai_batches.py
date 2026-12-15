#!/usr/bin/env python3
"""Split gap_sources_for_ai_review_2026-12-04_v2.csv into paste-ready text batches
for a chat UI that can't take the file attachment. Compresses by pulling the
per-status boilerplate (instruction_for_ai / what_a_good_answer_looks_like /
hard_constraints -- confirmed identical within each status bucket) into one
shared preamble, then emits compact per-row data as flat, self-contained lines
packed into size-capped files so no single paste is too big.
"""
import csv
from collections import defaultdict
from pathlib import Path

SRC = Path(__file__).parent / "gap_sources_for_ai_review_2026-12-04_v2.csv"
OUT_DIR = Path(__file__).parent / "ai_batches"
OUT_DIR.mkdir(exist_ok=True)
for f in OUT_DIR.glob("*.txt"):
    f.unlink()

with open(SRC, newline="", encoding="utf-8") as f:
    rows = list(csv.DictReader(f))


def truncate(text, limit):
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut + "..."


# "declined" known_issue text carries full research narratives (avg 890 chars,
# up to 2927) -- the ask for this bucket is just "does the AI know something
# this gist doesn't already cover", so a trimmed gist is enough and keeps the
# paste-able file count sane. Full text stays for the other 4 statuses, where
# the AI needs the real detail to act on.
for row in rows:
    if row["status"] == "declined":
        row["known_issue"] = truncate(row["known_issue"], 220)

templates = {}
hard_constraints = None
for row in rows:
    s = row["status"]
    if s not in templates:
        templates[s] = {
            "instruction_for_ai": row["instruction_for_ai"],
            "good": row["what_a_good_answer_looks_like"],
        }
    hard_constraints = row["hard_constraints"]

STATUS_ORDER = ["walled", "declined", "built-not-verified", "no source known", "sourced-not-built"]
MAX_CHARS = 45_000

PREAMBLE = f"""ROUND 3 PREAMBLE -- read this once, applies to every data batch that follows in
this message and the ones after it. Do not repeat this back to me; just apply it.

HARD CONSTRAINTS (every row, every status):
{hard_constraints}

Each data batch below is plain rows. The columns, in order, are:
STATE | COUNTY (or COUNTIES: list, when several share one identical reason) | COLUMN | EST_ROWS_AFFECTED | KNOWN_ISSUE | SOURCE_ON_FILE | NEXT_ACTION_ON_FILE

Every batch is tagged with its STATUS at the top. What that status means and
what I need back for rows under it:

""" + "\n\n".join(
    f"=== STATUS = {s.upper()} ===\n{templates[s]['instruction_for_ai']}\nGOOD ANSWER LOOKS LIKE: {templates[s]['good']}"
    for s in STATUS_ORDER
) + """

There will be several numbered batches after this, all for ROUND 3. Work through
each one and reply grouped the same way (by status, then by county/column) so I
can match your answers back to the row. For "declined" rows, only reply if you
have a genuinely new angle -- silence/skip is a valid answer if you agree it's
still dead.
"""

(OUT_DIR / "00_preamble.txt").write_text(PREAMBLE, encoding="utf-8")


def group_to_lines(state, col, grows):
    """Return a list of self-contained lines for one (state, column) group --
    one merged line if every county shares the identical issue/source/next_action,
    otherwise one line per county."""
    issues = {g["known_issue"] for g in grows}
    sources = {g["source_on_file"] for g in grows}
    nexts = {g["next_action_on_file"] for g in grows}
    if len(issues) == 1 and len(sources) == 1 and len(nexts) == 1 and len(grows) > 1:
        counties = ", ".join(sorted({g["county"] or "(statewide)" for g in grows}))
        total_est = sum(int(g["est_rows_affected"] or 0) for g in grows)
        return [f"{state} | COUNTIES: {counties} | {col} | {total_est} | "
                f"{grows[0]['known_issue']} | {grows[0]['source_on_file']} | {grows[0]['next_action_on_file']}"]
    return [f"{state} | {g['county'] or '(statewide)'} | {col} | {g['est_rows_affected']} | "
            f"{g['known_issue']} | {g['source_on_file']} | {g['next_action_on_file']}"
            for g in grows]


by_status = defaultdict(list)
for row in rows:
    by_status[row["status"]].append(row)

def lines_for_status(status):
    srows = by_status[status]
    groups = defaultdict(list)
    for r in srows:
        groups[(r["state"], r["column"])].append(r)
    out = []
    for (state, col), grows in sorted(groups.items()):
        lines = group_to_lines(state, col, grows)
        if len(lines) == 1 and lines[0].count(" | ") >= 6 and "COUNTIES:" in lines[0]:
            out.append((lines[0], len(grows)))
        else:
            for ln in lines:
                out.append((ln, 1))
    return out


manifest = []
batch_num = 1

# The three small buckets (built-not-verified, no source known, sourced-not-built)
# combine to well under one cap -- ship them as a single file instead of three.
SMALL_STATUSES = ["built-not-verified", "no source known", "sourced-not-built"]
LARGE_STATUSES = [s for s in STATUS_ORDER if s not in SMALL_STATUSES]

for status in LARGE_STATUSES:
    all_lines = lines_for_status(status)
    subfiles, cur_lines, cur_chars, cur_rows = [], [], 0, 0
    for line, nrows in all_lines:
        if cur_lines and cur_chars + len(line) > MAX_CHARS:
            subfiles.append((cur_lines, cur_rows))
            cur_lines, cur_chars, cur_rows = [], 0, 0
        cur_lines.append(line)
        cur_chars += len(line) + 1
        cur_rows += nrows
    if cur_lines:
        subfiles.append((cur_lines, cur_rows))

    base = status.replace(" ", "_")
    n_parts = len(subfiles)
    for i, (lines, nrows_in_part) in enumerate(subfiles, start=1):
        part_suffix = f"_part{i}of{n_parts}" if n_parts > 1 else ""
        header = f"BATCH STATUS = {status.upper()}{f'  (part {i}/{n_parts})' if n_parts > 1 else ''}\n"
        body = header + "\n".join(lines)
        fname = f"{batch_num:02d}_{base}{part_suffix}.txt"
        (OUT_DIR / fname).write_text(body, encoding="utf-8")
        manifest.append((fname, nrows_in_part, len(body)))
        batch_num += 1

# Combined small-bucket file (lowest priority of the lot, after declined).
small_sections = []
small_total_rows = 0
for status in SMALL_STATUSES:
    lines = [ln for ln, _ in lines_for_status(status)]
    small_total_rows += sum(n for _, n in lines_for_status(status))
    small_sections.append(f"BATCH STATUS = {status.upper()}\n" + "\n".join(lines))
body = "\n\n".join(small_sections)
fname = f"{batch_num:02d}_built-not-verified_no-source-known_sourced-not-built.txt"
(OUT_DIR / fname).write_text(body, encoding="utf-8")
manifest.append((fname, small_total_rows, len(body)))
batch_num += 1

print(f"Preamble: {len(PREAMBLE)} chars")
print(f"{len(manifest)} data batches written to {OUT_DIR}:")
total_rows = 0
total_chars = len(PREAMBLE)
max_chars_seen = 0
for fname, nrows, nchars in manifest:
    print(f"  {fname}: {nrows} rows, {nchars} chars (~{nchars // 4} tokens)")
    total_rows += nrows
    total_chars += nchars
    max_chars_seen = max(max_chars_seen, nchars)
print(f"TOTAL: {total_rows} rows (expect 2527), {total_chars} chars (~{total_chars // 4} tokens)")
print(f"Largest single file: {max_chars_seen} chars")
