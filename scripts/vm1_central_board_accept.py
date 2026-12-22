#!/usr/bin/env python3
"""VM1: check a just-copied central board in <root>/incoming and swap it in as <root>/docs.

Run by scripts/central_board_push.sh (on the central host) after its rsync. Nothing is renamed
unless every check passes, so a short or damaged copy leaves the previous one live:

  * every part the manifest names is present, and no other part file is;
  * each part's size and sha256 match the manifest;
  * each part is read and its rows counted; per part and in total they match the manifest.

The swap waits for an exclusive lock on <root>/.lock. The dashboard build holds that lock shared
while it reads, so a build never sees half of one copy and half of the next.

Also checks VM1's disk again: the owner's rule is never under 6GB free. Prints one JSON line.

    python3.12 scripts/vm1_central_board_accept.py /home/opc/central_board [--check-only]
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

FLOOR_BYTES = 6 * 1024 ** 3
LOCK_WAIT_S = 1200


def check(incoming: Path) -> dict:
    man = json.loads((incoming / "board.manifest.json").read_text())
    files = man["parts"]["files"]
    names = {f["name"] for f in files}
    on_disk = {p.name for p in incoming.glob("listings_part_*.json.gz")}
    problems = []
    if on_disk != names:
        problems.append(f"file set differs: missing {sorted(names - on_disk)[:5]}, extra {sorted(on_disk - names)[:5]}")
    rows = 0
    for f in files:
        p = incoming / f["name"]
        if not p.is_file():
            continue
        data = p.read_bytes()
        if len(data) != f["bytes"]:
            problems.append(f"{f['name']}: size {len(data)} != manifest {f['bytes']}")
            continue
        if hashlib.sha256(data).hexdigest() != f["sha256"]:
            problems.append(f"{f['name']}: sha256 differs from the manifest")
            continue
        try:
            n = len(json.loads(gzip.decompress(data)))
        except Exception as exc:  # noqa: BLE001 - any unreadable part fails the copy
            problems.append(f"{f['name']}: unreadable ({type(exc).__name__})")
            continue
        if n != f["records"]:
            problems.append(f"{f['name']}: {n} rows != manifest {f['records']}")
        rows += n
    if rows != man["count"]:
        problems.append(f"row total {rows} != manifest {man['count']}")
    return {"parts": len(files), "parts_on_disk": len(on_disk), "rows": rows,
            "manifest_rows": man["count"], "written_at": man.get("written_at"), "problems": problems}


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    check_only = "--check-only" in sys.argv
    if len(args) != 1:
        print("usage: vm1_central_board_accept.py <root> [--check-only]", file=sys.stderr)
        return 2
    root = Path(args[0])
    incoming, live, old = root / "incoming", root / "docs", root / "docs.old"
    t0 = time.time()
    out = check(incoming)
    out["check_s"] = round(time.time() - t0, 1)
    out["free_mb"] = shutil.disk_usage(root).free // 2 ** 20
    if shutil.disk_usage(root).free < FLOOR_BYTES:
        out["problems"].append(f"VM1 has {out['free_mb']}MB free, under the 6144MB floor")
    out["ok"] = not out["problems"]
    if not out["ok"]:
        shutil.rmtree(incoming, ignore_errors=True)  # give the space back; the old copy stays live
        out["action"] = "rejected, incoming removed"
        out["problems"] = out["problems"][:8]
        print(json.dumps(out))
        return 1
    if check_only:
        out["action"] = "checked only"
        print(json.dumps(out))
        return 0
    with open(root / ".lock", "w") as lk:
        deadline = time.time() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() > deadline:
                    out.update(ok=False, action="a dashboard build held the copy for 20 minutes; incoming left for the next run")
                    print(json.dumps(out))
                    return 1
                time.sleep(5)
        shutil.rmtree(old, ignore_errors=True)
        if live.exists():
            live.rename(old)
        incoming.rename(live)
        shutil.rmtree(old, ignore_errors=True)
    out["action"] = "swapped in"
    out["free_mb_after"] = shutil.disk_usage(root).free // 2 ** 20
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
