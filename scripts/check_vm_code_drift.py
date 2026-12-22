#!/usr/bin/env python3
"""Which files under src/foreclosure_scraper differ between the Mac's committed HEAD and each
VM's live copy. Read-only: one ssh per VM (md5sum + mtime), nothing is written anywhere.

Why (2026-12-22): two sessions deployed to VM3 by scp and one overwrote the other's scorer with
an older copy; nobody saw it for two hours. Run this after every deploy and on each fleet pass.

    python scripts/check_vm_code_drift.py            # both VMs
    python scripts/check_vm_code_drift.py --vm vm3   # one
    python scripts/check_vm_code_drift.py --all      # also list files only one side has

The VMs keep their own histories, so some drift is expected (board_db.py, web_artifact.py are
patched in place there, never overwritten). The list is for a person to read, not a gate.
Exit status: 0 no drift, 1 drift, 2 a VM could not be read.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SRC = "src/foreclosure_scraper"
VMS = {
    "vm3": ("opc@137.131.50.151", "/home/opc/foreclosure-scraper"),
    "vm1": ("opc@129.146.168.104", "/home/opc/foreclosure-scraper-db"),
}
KEY = os.path.expanduser(os.environ.get("VM_SSH_KEY", "~/.ssh/oracle_vm_correct"))


def head_hashes() -> dict[str, str]:
    names = subprocess.run(["git", "ls-tree", "-r", "--name-only", "HEAD", SRC], cwd=REPO,
                           capture_output=True, text=True, check=True).stdout.split("\n")
    out = {}
    for n in names:
        if n.endswith(".py"):
            blob = subprocess.run(["git", "show", f"HEAD:{n}"], cwd=REPO, capture_output=True, check=True).stdout
            out[n[len(SRC) + 1:]] = hashlib.md5(blob).hexdigest()
    return out


def vm_hashes(host: str, root: str) -> dict[str, tuple[str, str]]:
    cmd = (f"cd {root}/{SRC} && find . -name '*.py' -not -path '*/__pycache__/*' -print0 | "
           "xargs -0 stat -c '%n %y' | while read -r f d t z; do "
           "echo \"$(md5sum \"$f\" | cut -c1-32) $d ${t%%.*} ${f#./}\"; done")
    r = subprocess.run(["ssh", "-i", KEY, "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", host, cmd],
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[:300] or f"ssh exit {r.returncode}")
    out = {}
    for line in r.stdout.splitlines():
        h, d, t, f = line.split(" ", 3)
        out[f] = (h, f"{d} {t[:5]}")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vm", choices=sorted(VMS), action="append")
    ap.add_argument("--all", action="store_true", help="also list files present on one side only")
    args = ap.parse_args(argv)
    head = head_hashes()
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--short", SRC], cwd=REPO, capture_output=True, text=True).stdout.strip()
    print(f"Mac HEAD {commit}: {len(head)} files under {SRC}"
          + (f" ({len(dirty.splitlines())} uncommitted changes on the Mac are NOT compared)" if dirty else ""))
    status = 0
    for name in args.vm or sorted(VMS):
        host, root = VMS[name]
        try:
            vm = vm_hashes(host, root)
        except Exception as e:  # noqa: BLE001
            print(f"\n{name}: could not be read: {e}")
            status = 2
            continue
        differ = sorted((vm[f][1], f) for f in head if f in vm and vm[f][0] != head[f])
        print(f"\n{name} ({root}): {len(differ)} files differ from HEAD, "
              f"{sum(1 for f in head if f not in vm)} missing on the VM, "
              f"{sum(1 for f in vm if f not in head)} only on the VM. VM file time (UTC), file:")
        for when, f in reversed(differ):
            print(f"  {when}  {f}")
        if args.all:
            for f in sorted(f for f in head if f not in vm):
                print(f"  missing on {name}: {f}")
            for f in sorted(f for f in vm if f not in head):
                print(f"  only on {name}:    {vm[f][1]}  {f}")
        if differ and status == 0:
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main())
