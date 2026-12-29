"""Mac: one round of the two-way verification-ledger sync with the VMs (2026-12-23).

    .venv/bin/python3.12 scripts/ledger_two_way_sync.py [--vm vm3] [--vm vm1] [--dry-run] [--pull-only]

Before this, verdicts only travelled VM3 -> Mac (tax_lien) and a VM never saw what the Mac or
the other VM had learned. Per VM, per signal, each round:

  pull   rsync the VM's ledger into data/ledger_sync/<vm>/ (changed files only; one mirror,
         overwritten in place). Read-only on the VM.
  Mac    merge the VM's copy into the Mac's (Ledger.merge_from: the newer answer wins whichever
         side holds it). Saved only when an entry actually changes, under the Mac board lock,
         after merging the file on disk back in (as the sweep's own save does).
  VM     if the VM's copy would gain anything from the Mac's, rsync the Mac's ledger to
         ~/ledger_incoming_mac on the VM (changed files only) and run
         scripts/vm_ledger_merge_incoming.py there for exactly those signals: under the VM's own
         ledger-writer lock and board lock. One rolling backup of the signals about to change
         (~/bak_ledger_two_way_latest.tgz) is replaced each time; backups do not pile up.

What each side would gain is decided by content here, from the mirror, so a round in which
nothing is new writes nothing anywhere. A merge that would move any latest answer back to an
older one is not saved, on either side, and is reported.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.verification import ledger as L  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock  # noqa: E402

VMS = {"vm3": ("opc@137.131.50.151", "/home/opc/foreclosure-scraper"),
       "vm1": ("opc@129.146.168.104", "/home/opc/foreclosure-scraper-db")}
#: seconds to wait on the VM for its running ledger writer to end. VM3's re-check batches run up
#: to 40 minutes, VM1's sweeps up to 90: a wait shorter than that would never get a turn.
LOCK_WAIT_S = {"vm3": 2700, "vm1": 5700}
KEY = str(Path.home() / ".ssh" / "oracle_vm_correct")
SSH = ["ssh", "-i", KEY, "-o", "ConnectTimeout=20", "-o", "BatchMode=yes"]
MAC = REPO / "docs" / "handoff" / "verification"
WORK = REPO / "data" / "ledger_sync"            # gitignored
STATE = WORK / "state.json"


def lines(led: L.Ledger) -> dict[str, str]:
    return {k: L.row_line(k, v) for k, v in led.rows.items()}


def merge_gain(dst: L.Ledger, src: L.Ledger) -> tuple[int, int]:
    """Merge src into dst IN PLACE. (entries added or changed in dst, latest answers that went
    back to an older one). 0 changed means dst already holds everything src knows."""
    before = lines(dst)
    was = {k: dict(e.get("latest") or {}) for k, e in dst.rows.items()}
    dst.merge_from(src)
    after = lines(dst)
    changed = sum(1 for k, v in after.items() if before.get(k) != v) + sum(1 for k in before if k not in after)
    return changed, sum(1 for k, old in was.items()
                        if k in dst.rows and not L.taken_back(dst.rows[k], old)
                        and went_back(old, dst.rows[k].get("latest") or {}))


def went_back(old: dict, new: dict) -> bool:
    """The latest answer was replaced by an OLDER one that the ledger's own rule does not prefer.
    (The rule's one case of older-wins is not a step back: a verifier's earlier decisive answer
    over its own later "could not tell", same version; Ledger.record and merge_from both keep it.)"""
    if str(new.get("checked_at") or "") >= str(old.get("checked_at") or ""):
        return False
    return not L._better(new, old)


def _sha(p: Path) -> str:
    return hashlib.sha1(p.read_bytes()).hexdigest() if p.is_file() else ""


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def sync_vm(vm: str, *, dry: bool, pull_only: bool, state: dict) -> dict:
    host, checkout = VMS[vm]
    mirror = WORK / vm
    mirror.mkdir(parents=True, exist_ok=True)
    r = _run(["rsync", "-a", "--delete", "-e", " ".join(SSH),
              f"{host}:{checkout}/docs/handoff/verification/", f"{mirror}/"], 900)
    if r.returncode != 0:
        return {"vm": vm, "error": f"pull failed: {r.stderr.strip()[:200]}"}
    seen = state.setdefault(vm, {})
    out = {"vm": vm, "checked": 0, "unchanged_skipped": 0, "mac_saved": {}, "vm_needs": {}, "problems": {}}
    push: list[str] = []
    sigs = sorted({p.name for d in (MAC, mirror) if d.is_dir() for p in d.iterdir() if p.is_dir()})
    for s in sigs:
        shas = [_sha(MAC / s / "manifest.json"), _sha(mirror / s / "manifest.json")]
        if seen.get(s) == shas:
            out["unchanged_skipped"] += 1
            continue
        out["checked"] += 1
        theirs, mine = L.Ledger.load(s, mirror, strict=False), L.Ledger.load(s, MAC, strict=False)
        if theirs.problems or mine.problems:
            out["problems"][s] = "unreadable copy: " + "; ".join(sorted({*theirs.problems, *mine.problems}))[:160]
            continue
        gained, back = merge_gain(mine, theirs)
        if back:
            out["problems"][s] = f"Mac: {back} latest answers would go back: not saved"
            continue
        if gained and not dry:
            with board_lock(REPO, owner=f"ledger_two_way_{s}", wait=1800):
                disk = L.Ledger.load(s, MAC, strict=False)
                if disk.problems:
                    out["problems"][s] = "Mac copy unreadable at save"
                    continue
                mine.merge_from(disk)       # another Mac writer saved meanwhile: keep its entries
                mine.save(host="mac-two-way")
        if gained:
            out["mac_saved"][s] = gained
        vm_gain, vm_back = merge_gain(theirs, mine)
        if vm_back:
            out["problems"][s] = f"{vm}: {vm_back} latest answers would go back: not pushed"
        elif vm_gain:
            out["vm_needs"][s] = vm_gain
            push.append(s)
        elif not gained and not dry:
            seen[s] = shas      # settled: neither side would gain; skip until a manifest changes
    if push and not dry and not pull_only:
        out["vm_merge"] = push_to_vm(vm, push)
    return out


def push_to_vm(vm: str, sigs: list[str]) -> dict:
    host, checkout = VMS[vm]
    r = _run(["rsync", "-a", "--delete", "-e", " ".join(SSH), f"{MAC}/", f"{host}:ledger_incoming_mac/"], 900)
    if r.returncode != 0:
        return {"error": f"push failed: {r.stderr.strip()[:200]}"}
    for src, dst in ((REPO / "scripts" / "vm_ledger_merge_incoming.py", "ledger_two_way_merge.py"),
                     (REPO / "src" / "foreclosure_scraper" / "verification" / "ledger.py", "ledger_mac.py"),
                     (REPO / "src" / "foreclosure_scraper" / "sc_tax_stage.py", "sc_tax_stage_mac.py"),
                     (REPO / "src" / "foreclosure_scraper" / "sc_county_sale_results.py",
                      "sc_county_sale_results_mac.py")):
        c = _run(["scp", "-q", "-i", KEY, "-o", "ConnectTimeout=20", str(src), f"{host}:{dst}"], 120)
        if c.returncode != 0:
            return {"error": f"copy of {dst} failed: {c.stderr.strip()[:160]}"}
    names = " ".join(sigs)
    remote = (f"set -e; cd {checkout}; "
              f"tar czf ~/bak_ledger_two_way_latest.tgz.tmp -C docs/handoff/verification "
              f"$(for s in {names}; do [ -d docs/handoff/verification/$s ] && echo $s; done) --files-from /dev/null; "
              f"mv -f ~/bak_ledger_two_way_latest.tgz.tmp ~/bak_ledger_two_way_latest.tgz; "
              f"set -o pipefail; .venv/bin/python3.12 ~/ledger_two_way_merge.py {checkout} ~/ledger_incoming_mac "
              f"--signals {','.join(sigs)} --apply --lock-wait {LOCK_WAIT_S[vm]} 2>&1 | grep -v '^20[0-9][0-9]-'")
    try:
        r = _run([*SSH, host, remote], LOCK_WAIT_S[vm] + 900)
    except subprocess.TimeoutExpired:
        return {"error": "the merge on the VM did not finish in time (it may still be running there)"}
    res = {"exit": r.returncode, "signals": {}}
    for ln in r.stdout.splitlines():
        if ln.startswith("{"):
            d = json.loads(ln)
            res["signals"][d.pop("signal")] = d
        elif ln.startswith("TOTAL"):
            res["total"] = ln[:300]
    if r.returncode != 0 or "total" not in res:  # no TOTAL line = the merge never finished
        res["stderr"] = (r.stderr or r.stdout)[-300:]
        res["error"] = f"merge on the VM failed (exit {r.returncode}): {res['stderr'].strip()[-160:]}"
    return res


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--vm", action="append", choices=sorted(VMS))
    ap.add_argument("--dry-run", action="store_true", help="pull and compare only: nothing saved on the Mac or a VM")
    ap.add_argument("--pull-only", action="store_true", help="merge into the Mac, do not touch a VM's ledger")
    args = ap.parse_args()
    WORK.mkdir(parents=True, exist_ok=True)
    state = json.loads(STATE.read_text()) if STATE.is_file() else {}
    rc = 0
    for vm in args.vm or ["vm3", "vm1"]:
        try:
            res = sync_vm(vm, dry=args.dry_run, pull_only=args.pull_only, state=state)
        except Exception as exc:  # noqa: BLE001 - one VM down must not stop the other
            res = {"vm": vm, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
        if res.get("error") or res.get("problems"):
            rc = 1
        print(json.dumps(res), flush=True)
    if not args.dry_run:
        STATE.write_text(json.dumps(state, indent=1, sort_keys=True))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
