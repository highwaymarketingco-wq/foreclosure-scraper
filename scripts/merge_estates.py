#!/usr/bin/env python3
"""Merge two estates JSONL files, deduping by (case_number, county, owner_name)."""
import json, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def merge(parts: list[Path], out: Path) -> int:
    seen = set()
    total = 0
    with open(out, "w") as f:
        for part in parts:
            if not part.exists():
                print(f"  SKIP (missing): {part}")
                continue
            count = 0
            with open(part) as pf:
                for line in pf:
                    li = json.loads(line)
                    key = (li.get("case_number", ""), li.get("county", ""), (li.get("owner_name") or "").lower())
                    if key in seen:
                        continue
                    seen.add(key)
                    f.write(line)
                    count += 1
            print(f"  {part.name}: +{count} unique")
            total += count
    return total

if __name__ == "__main__":
    parts = [ROOT / "data" / p for p in [
        "nc_ecourts_estates_365d_part1.jsonl",
        "nc_ecourts_estates.jsonl",  # part 2 (missing counties) overwrites this
    ]]
    out = ROOT / "data" / "nc_ecourts_estates_365d_merged.jsonl"
    print("Merging estates parts...")
    total = merge(parts, out)
    print(f"\nMerged total: {total} unique records")
    print(f"Output: {out} ({out.stat().st_size / 1024 / 1024:.0f}MB)")

    # Copy merged to main file
    import shutil
    shutil.copy(out, ROOT / "data" / "nc_ecourts_estates.jsonl")
    print(f"Copied to data/nc_ecourts_estates.jsonl")
