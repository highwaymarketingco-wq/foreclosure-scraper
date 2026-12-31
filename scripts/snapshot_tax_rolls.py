#!/usr/bin/env python3
"""Dated copy of every raw tax-roll pull (rule 39: keep a roll per year so repeat and
paid-then-lapsed delinquency can be seen).

Reads the pull's raw batches under data/pull_2026-12 (VM batches and the Mac lane's JSON) and writes
data/roll_snapshots/<year>/<YYYY-MM-DD>/<slug>[__<origin>].jsonl.gz plus a .meta.json. A snapshot is
never overwritten. Rows carry owner names: the directory is under gitignored data/ and is in
scripts/backup_local_state.sh. Dry run by default; --apply writes.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402

#: a source is a tax roll or a list cut from one (not a court, probate, deed or sheriff source)
ROLL = re.compile(r"tax|qpaybill|catalis|_flc|overage|surplus_properties|sumter_surplus|forfeited_land|delinquent")
NOT_ROLL = re.compile(r"foreclosure|_rod|probate|dor_tax|state_tax_lien|auction")


def is_roll(slug: str) -> bool:
    return bool(ROLL.search(slug)) and not NOT_ROLL.search(slug)


def _day(stamp: str | None, fallback: Path) -> str:
    if stamp and re.match(r"\d{4}-\d{2}-\d{2}", str(stamp)):
        return str(stamp)[:10]
    return datetime.fromtimestamp(fallback.stat().st_mtime, timezone.utc).date().isoformat()


def batches(base: Path):
    """(slug, origin, pull day, outcome, row iterator factory) for every roll source found."""
    for done in sorted(base.glob("vm*/*/*/done")):
        d = done.parent
        root = d / "batch" / "stealth_leads"
        man = store.read_manifest(root)
        if man is None or not is_roll(d.name):
            continue
        rows = [e for e in man["shards"]]
        outcome = ",".join(sorted({str(e.get("outcome")) for e in man.get("by_source") or []})) or "unknown"
        if done.read_text().strip() != "0":
            outcome = f"exit {done.read_text().strip()} ({outcome})"

        def read(root=root, man={**man, "shards": rows}):
            st: dict = {}
            yield from store.iter_shard_rows(root, man, st)
            bad = {k: v for k, v in st.items() if v and k != "shards_read"}
            if bad:
                raise ValueError(f"damaged batch {root}: {bad}")

        yield d.name, d.relative_to(base).parts[0], _day(man.get("generated_at"), done), outcome, read
    mac = base / "mac_lane.json"
    if mac.exists():
        data = json.loads(mac.read_text())
        data = data if isinstance(data, list) else data.get("listings") or data.get("leads") or []
        by_slug: dict[str, list] = {}
        for r in data:
            if is_roll(str(r.get("source") or "")):
                by_slug.setdefault(r["source"], []).append(r)
        for slug, rows in sorted(by_slug.items()):
            yield slug, "mac", _day(None, mac), "unknown", (lambda rows=rows: iter(rows))


def snapshot(base: Path, dest: Path, apply: bool) -> dict:
    counts = {"written": 0, "would write": 0, "already held": 0, "empty": 0, "damaged": 0}
    for slug, origin, day, outcome, read in batches(base):
        name = f"{re.sub(r'[^A-Za-z0-9_.-]+', '_', slug)}__{origin}"
        folder = dest / day[:4] / day
        out, meta = folder / f"{name}.jsonl.gz", folder / f"{name}.meta.json"
        if meta.exists():
            counts["already held"] += 1
            continue
        tmp = folder / f".{name}.partial"
        n, sha = 0, hashlib.sha256()
        try:
            if apply:
                folder.mkdir(parents=True, exist_ok=True)
                os.chmod(dest, 0o700)
            with (gzip.open(tmp, "wt", encoding="utf-8") if apply else open(os.devnull, "w")) as fh:
                for row in read():
                    line = json.dumps(row, default=str) + "\n"
                    sha.update(line.encode("utf-8"))
                    fh.write(line)
                    n += 1
        except ValueError as exc:
            print(exc)
            counts["damaged"] += 1
            tmp.unlink(missing_ok=True)
            continue
        if not n:
            counts["empty"] += 1
            tmp.unlink(missing_ok=True)
            continue
        print(f"{day}  {name}  rows={n:,}  outcome={outcome}")
        if not apply:
            counts["would write"] += 1
            continue
        os.replace(tmp, out)
        meta.write_text(json.dumps({"slug": slug, "origin": origin, "pulled_on": day, "rows": n,
                                    "outcome": outcome, "sha256_of_lines": sha.hexdigest()}, indent=1) + "\n")
        counts["written"] += 1
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--base", type=Path, default=ROOT / "data" / "pull_2026-12")
    ap.add_argument("--dest", type=Path, default=ROOT / "data" / "roll_snapshots")
    a = ap.parse_args(argv)
    print(snapshot(a.base, a.dest, a.apply))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
