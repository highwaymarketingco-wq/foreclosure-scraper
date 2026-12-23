"""Pull one verification-ledger signal's shards from VM1 (read-only there) and merge_from()
them into the Mac's copy, saving only the shards whose bytes actually changed.

VM1's new checkout (~/foreclosure-scraper-db) has HANDOFF_PUSH=0, so verification_sweep.py's
own git-publish path never reaches the Mac for it (see scripts/verification_sweep.py and
src/foreclosure_scraper/verification/ledger.py's publish_ledgers). This is the fallback:
pull the shard directory over scp, merge_from() in memory (lock-free -- it is pure computation,
no board or ledger file is touched), then take the Mac board lock ONLY around save(), which
writes just the changed shards and the manifest. The board lock, not a ledger-specific one, is
still what verification_ledger.git's own commit/rebase path takes (see publish_ledgers /
run_pull_rebase in ledger.py) -- using the same lock here means this never races that path.

    .venv/bin/python3.12 scripts/merge_vm1_ledger_signal.py tax_lien --wait 1800
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.verification.ledger import Ledger  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock  # noqa: E402

DEFAULT_VM_HOST = "opc@129.146.168.104"
DEFAULT_SSH_KEY = str(Path.home() / ".ssh" / "oracle_vm_correct")
DEFAULT_VM_CHECKOUT = "/home/opc/foreclosure-scraper-db"


def pull_vm1_shards(signal: str, vm_host: str, ssh_key: str, vm_checkout: str, dest: Path) -> int:
    """scp the signal's shard directory from VM1, read-only there. Returns the file count."""
    remote = f"{vm_checkout}/docs/handoff/verification/{signal}"
    dest.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["scp", "-i", ssh_key, "-o", "ConnectTimeout=20", "-rq", f"{vm_host}:{remote}/.",
         str(dest)],
        check=True, timeout=120,
    )
    return sum(1 for _ in dest.glob("*.json"))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("signal")
    ap.add_argument("--vm-host", default=DEFAULT_VM_HOST)
    ap.add_argument("--ssh-key", default=DEFAULT_SSH_KEY)
    ap.add_argument("--vm-checkout", default=DEFAULT_VM_CHECKOUT)
    ap.add_argument("--wait", type=float, default=1800.0,
                     help="seconds to wait for the board lock, taken only around save() "
                          "(default 1800; the pull and merge_from above are lock-free)")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix=f"vm1_ledger_{args.signal}_"))
    try:
        vm1_dir = tmp / args.signal
        n = pull_vm1_shards(args.signal, args.vm_host, args.ssh_key, args.vm_checkout, vm1_dir)
        print(f"pulled {n} shard file(s) for {args.signal} from VM1 (read-only there)")

        mac = Ledger.load(args.signal, REPO / "docs" / "handoff" / "verification", strict=False)
        before = len(mac.rows)
        vm1 = Ledger.load(args.signal, tmp, strict=False)
        vm1_n = len(vm1.rows)

        merged = mac.merge_from(vm1)   # lock-free: pure in-memory computation
        after = len(merged.rows)

        with board_lock(REPO, owner=f"merge_vm1_ledger_{args.signal}", wait=args.wait):
            # Another puller may have saved since this copy was read (the two-way sync,
            # scripts/ledger_two_way_sync.py, 2026-12-23): merge the file on disk back in, as
            # the sweep's own save does, so neither overwrites the other's entries.
            disk = Ledger.load(args.signal, REPO / "docs" / "handoff" / "verification", strict=False)
            if not disk.problems:
                merged.merge_from(disk)
            saved_path = merged.save(host="cashhigh-mac-merge")

        print(f"{args.signal}: before={before} vm1={vm1_n} after={after} saved_to={saved_path}")
        print(f"problems: {mac.problems}")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
