#!/usr/bin/env python3
"""Remove people's names from every verification ledger on this machine (Ledger.scrub_names).

The ledger files are pushed to a public repo. Every save scrubs by itself since 2026-12-24; this
rewrites the files now, and reports what a ledger still held. Dry run by default.

  scripts/scrub_ledger_names.py [--apply] [--signal tax_lien ...] [--sweep-does-not-write SIGNAL ...]

--apply takes the sweep run lock; when a sweep holds it, only signals named with
--sweep-does-not-write are written (check the sweep's command line first)."""
from __future__ import annotations

import argparse
import fcntl
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.verification import ledger as L  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--signal", action="append", default=[])
    ap.add_argument("--sweep-does-not-write", action="append", default=[])
    args = ap.parse_args(argv)
    d = L.ledger_dir()
    signals = args.signal or sorted({p.stem if p.suffix == ".json" else p.name for p in d.iterdir()
                                     if p.is_dir() or p.suffix == ".json"})
    lock = REPO / "logs" / ".verification_sweep.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    left = 0
    with open(lock, "a") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            free = True
        except OSError:
            free = False
        for s in signals:
            try:
                led = L.Ledger.load(s, strict=True)
            except Exception as exc:  # noqa: BLE001
                print(f"{s}: not read ({type(exc).__name__}: {str(exc)[:80]})")
                continue
            n = led.scrub_names()
            found = n["row_owner_names"] + n["evidence_names"]
            if not found:
                print(f"{s}: clean ({len(led.rows)} entries)")
                continue
            if not args.apply:
                print(f"{s}: {n} of {len(led.rows)} entries, DRY RUN")
                left += found
            elif free or s in args.sweep_does_not_write:
                led.merge_from(L.Ledger.load(s, strict=True))
                led.save()
                again = L.Ledger.load(s, strict=True).scrub_names()
                print(f"{s}: removed {n}; on disk now {again}")
                left += again["row_owner_names"] + again["evidence_names"]
            else:
                print(f"{s}: {n} NOT WRITTEN, a sweep holds the run lock")
                left += found
    return 0 if not left else 1


if __name__ == "__main__":
    raise SystemExit(main())
