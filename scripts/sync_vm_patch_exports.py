"""Mac side of the VM<->origin patch-export sync (2026-11-19).

THE PROBLEM. The VM's self-looping wrappers (meck_gis_attrs, meck_code_enforcement,
gis_attrs_boardwide, meck_tax, deed_chain_v2, run_comps_sweep) each read+patch a LOCAL copy of
the board. The VM has no reliable path to push that work back to origin: the board files are
gzipped JSON -- binary, not line/byte-mergeable -- so a naive git rebase/merge between two
independently-patched copies hits real conflicts a tool cannot safely auto-resolve (tried and
aborted 2026-11-19, see project_vm_checkout_264_behind_2026-11-19.md). Blindly taking "ours" or
"theirs" on a binary conflict risks silently discarding real patches from one side.

THE FIX. A patch passed to web_artifact.patch_existing_rows() is already identity-keyed
(Listing.dedupe_key() -> field updates), not tied to any particular board FILE state -- the
same shape every backfill script in this codebase already trusts, because the function always
re-streams the CURRENT board fresh and matches by identity. That means a patch computed on the
VM can be safely REPLAYED, by this same function, against a completely different (newer) board
snapshot on a different machine -- no file-level merge involved at all.

Every VM wrapper invocation sets PATCH_EXPORT_DIR, which makes patch_existing_rows() (see its
own CROSS-MACHINE PATCH EXPORT block) additionally drop its raw `patches` dict as a small JSON
file there, independent of and never blocking its normal local board write. This script:
  1. pulls those export files off the VM over the existing SSH connection (scp, one file at a
     time -- no rsync dependency assumed on either end),
  2. replays each one's `patches` dict through patch_existing_rows() against THIS machine's
     current, origin-synced board, inside the normal board_lock(),
  3. commits + pushes the result the same way every other script in this session has,
     With --merge, all pulled files are replayed in as few board writes as possible (one,
     unless a file re-keys rows; see merge_payloads()), instead of one full write per file.
  4. on success, moves the VM-side files it consumed into patch_export/synced/ (never deletes
     outright -- a failed run leaves them in place to retry next time, a successful run keeps
     them around for audit rather than erasing history).

Deliberately NOT a git operation anywhere in this flow -- see the module docstring above for
why that path was tried and abandoned.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STOP_FILE = REPO / "var" / "vm_patch_sync.stop"
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.web_artifact import (  # noqa: E402
    _APPEND_SIG_FIELDS, board_lock, patch_existing_rows,
)
from foreclosure_scraper.rod_binding import is_bound_only, is_name_search_block  # noqa: E402

DEFAULT_VM_HOST = "opc@129.146.168.104"
DEFAULT_SSH_KEY = str(Path.home() / ".ssh" / "oracle_vm_correct")
DEFAULT_VM_EXPORT_DIR = "/home/opc/foreclosure-scraper/patch_export"


def _ssh(host: str, key: str, remote_cmd: str, timeout: int = 30) -> str:
    out = subprocess.run(
        ["ssh", "-i", key, "-o", "ConnectTimeout=10", "-o", "BatchMode=yes", host, remote_cmd],
        capture_output=True, text=True, timeout=timeout, check=True,
    )
    return out.stdout


def _scp_pull(host: str, key: str, remote_path: str, local_path: Path, timeout: int = 60) -> None:
    subprocess.run(
        ["scp", "-i", key, "-o", "ConnectTimeout=10", "-o", "BatchMode=yes",
         f"{host}:{remote_path}", str(local_path)],
        capture_output=True, text=True, timeout=timeout, check=True,
    )


def list_vm_exports(host: str, key: str, vm_dir: str) -> list[str]:
    """Filenames only (no path), oldest-looking-first by name (names are
    f"{unix_ts}_{8 hex}.json" from the exporter, so a plain sort is chronological)."""
    out = _ssh(host, key, f"cd {vm_dir} 2>/dev/null && ls -1 *.json 2>/dev/null || true")
    names = sorted(n for n in out.splitlines() if n.strip().endswith(".json"))
    return names


def pull_exports(host: str, key: str, vm_dir: str, names: list[str], local_dir: Path) -> list[Path]:
    local_dir.mkdir(parents=True, exist_ok=True)
    pulled: list[Path] = []
    for name in names:
        dest = local_dir / name
        _scp_pull(host, key, f"{vm_dir}/{name}", dest)
        pulled.append(dest)
    return pulled


def mark_synced_on_vm(host: str, key: str, vm_dir: str, names: list[str]) -> None:
    if not names:
        return
    _ssh(host, key, f"mkdir -p {vm_dir}/synced")
    # One mv per file via a single ssh round-trip, rather than one round-trip per file.
    cmd = " && ".join(f"mv -f {vm_dir}/{n} {vm_dir}/synced/{n}" for n in names)
    _ssh(host, key, cmd)


#: raw fields this machine has withdrawn into a `<field>_candidates` twin (2026-12-23): name-only
#: deed blocks, address-matched storm records, unconfirmed phone, skip-trace and mailing blocks.
#: A VM still holds the old field on its own board, and a VM patch that re-serialises a whole row
#: (the comps sweep and the GIS-attributes writer did, 2026-12-17) carries it back. Add a field
#: here when it is withdrawn to a twin. gis and deed_chain: the Asheville lookup blocks (2026-12-23).
#: A field is dropped only on a row where the twin exists and the field itself is absent here.
WITHHELD_FIELDS = ("rod", "storm_damage", "owner_phone", "skip_trace", "owner_mailing", "gis", "deed_chain",
                   "last_sale", "tenure", "cama", "owner_conflict")


def board_raws_for_key(docs: Path):
    """lookup(dedupe_key) -> the raw dicts of this machine's rows with that key. On a board that
    is not database-routed the rows cannot be read cheaply: the lookup then returns nothing, and
    only the rule that needs no lookup (a whole name-search deed block) applies."""
    from foreclosure_scraper import board_db
    if not board_db.routes(docs):
        return lambda key: []
    conn = board_db.connect()

    def lookup(key: str) -> list:
        out = []
        for (doc,) in conn.execute("SELECT doc FROM listings WHERE dedupe_key=?", (key,)):
            raw = json.loads(doc).get("raw")
            out.append(raw if isinstance(raw, dict) else {})
        return out
    return lookup


def drop_withheld(patches: dict, lookup) -> tuple[dict, Counter]:
    """`patches` without the raw fields that would put back something this machine withdrew.
    Returns (patches, how many times each field was dropped).

      raw.rod that is a whole name-search summary: always dropped (a name search is stored in
        raw.rod_candidates; raw.rod holds only bound instruments).
      any WITHHELD_FIELDS field: dropped when a row with that key here has `<field>_candidates`
        and no `<field>` (it was withdrawn here). A bound-only raw.rod and an explicit None pass.

    Everything else in the patch is kept; a patch left with nothing is dropped whole."""
    out: dict = {}
    dropped: Counter = Counter()
    for key, upd in patches.items():
        raw = upd.get("raw") if isinstance(upd, dict) else None
        if not isinstance(raw, dict) or not any(f in raw for f in WITHHELD_FIELDS):
            out[key] = upd
            continue
        here = None
        kept = dict(raw)
        for field in WITHHELD_FIELDS:
            value = raw.get(field)
            if value is None:
                continue
            if field == "rod":
                if is_name_search_block(value):
                    dropped["rod (whole name-search block)"] += 1
                    del kept[field]
                    continue
                if is_bound_only(value):
                    continue
            if here is None:
                here = lookup(key)
            if any(r.get(f"{field}_candidates") is not None and r.get(field) is None for r in here):
                dropped[f"{field} (withdrawn here)"] += 1
                del kept[field]
        rest = {k: v for k, v in upd.items() if k != "raw"}
        if kept:
            rest["raw"] = kept
        if rest:
            out[key] = rest
    return out, dropped


def board_rows_for_key(docs: Path):
    """lookup(dedupe_key) -> this machine's rows with that key, as dicts with the address fields
    (street_address, city, zip_code, state). Nothing on a board that is not database-routed."""
    from foreclosure_scraper import board_db
    if not board_db.routes(docs):
        return lambda key: []
    conn = board_db.connect()

    def lookup(key: str) -> list:
        return [json.loads(doc) for (doc,) in conn.execute("SELECT doc FROM listings WHERE dedupe_key=?", (key,))]
    return lookup


def recompute_absentee(patches: dict, row_lookup) -> tuple[dict, Counter]:
    """`patches` with the absentee flag of every incoming raw.owner_mailing block recomputed by
    the current rule (absentee_rule.absentee_reason), from the block's own situs and mailing and
    this machine's row for the city, zip, state and fallback street address.

    A VM computed its flag with whatever code it ran when it exported the patch; replaying that
    flag put a stale answer back over a corrected one (65 rows, 2026-12-23). The flag is a
    function of the block, so the receiving side decides it. Returns (patches, how many flags
    were changed, by 'old -> new'). A block with no mailing, or a bare string, passes unchanged."""
    from foreclosure_scraper.absentee_rule import absentee_reason
    out: dict = {}
    changed: Counter = Counter()
    for key, upd in patches.items():
        raw = upd.get("raw") if isinstance(upd, dict) else None
        om = raw.get("owner_mailing") if isinstance(raw, dict) else None
        if not isinstance(om, dict) or not om.get("mailing"):
            out[key] = upd
            continue
        rows = row_lookup(key)
        row = rows[0] if rows else {}
        new, why = absentee_reason(om.get("situs") or row.get("street_address") or upd.get("street_address"),
                                   om.get("mailing"), row.get("city") or upd.get("city"),
                                   row.get("zip_code") or upd.get("zip_code"), row.get("state") or upd.get("state"))
        old = om.get("absentee")
        if new is not (old if old in (True, False) else None):
            changed[f"{old} -> {new}"] += 1
        out[key] = {**upd, "raw": {**raw, "owner_mailing": {**om, "absentee": new, "absentee_reason": why}}}
    return out, changed


def apply_export(payload: dict, docs: Path, source_name: str) -> dict:
    patches, dropped = drop_withheld(payload.get("patches") or {}, board_raws_for_key(docs))
    if dropped:
        print(f"  {source_name}: withheld fields dropped from the VM patch: {dict(dropped)}")
    patches, changed = recompute_absentee(patches, board_rows_for_key(docs))
    if changed:
        print(f"  {source_name}: absentee flag recomputed on incoming owner_mailing blocks: {dict(changed)}")
    summary = dict(payload.get("summary") or {})
    summary["vm_patch_sync_source"] = source_name
    summary["vm_patch_sync_host"] = payload.get("host")
    summary["vm_patch_sync_exported_at"] = payload.get("exported_at")
    return patch_existing_rows(patches, summary, docs_dir=docs)


# Fields that feed Listing.dedupe_key(). A patch that sets one can change which row a LATER
# patch's key matches, so merging across it would not equal replaying in order.
_IDENTITY_FIELDS = frozenset(_APPEND_SIG_FIELDS)


def _combine(old: dict, new: dict) -> dict:
    """One key's patch after `old` then `new`, the same way patch_existing_rows() applies two
    calls in a row: a dict "raw" shallow-merges into raw, every other field overwrites."""
    out = dict(old)
    if isinstance(new.get("raw"), dict):
        raw = dict(old["raw"]) if isinstance(old.get("raw"), dict) else {}
        raw.update(new["raw"])
        out["raw"] = raw
    for field, value in new.items():
        if field != "raw":
            out[field] = value
    return out


def merge_payloads(items: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """Fold consecutive export files into as few patch_existing_rows() calls as possible.

    Replaying N files one at a time costs N full board rewrites on a file board. A spoke VM on
    BOARD_DB saves in seconds, so it produces many small files; replayed one by one they would
    move the slow part onto this machine. Merging gives the same rows in ONE rewrite.

    Files stay in order. A file whose patches set an identity field (_IDENTITY_FIELDS) is
    replayed alone, between the merged runs before and after it, so re-keyed rows match
    exactly as they would have one file at a time."""
    batches: list[tuple[str, dict]] = []
    run: list[tuple[str, dict]] = []

    def flush():
        if not run:
            return
        if len(run) == 1:
            batches.append(run[0])
        else:
            patches: dict = {}
            for _, payload in run:
                for key, upd in (payload.get("patches") or {}).items():
                    patches[key] = _combine(patches.get(key, {}), upd)
            name = f"{run[0][0]}..{run[-1][0]} ({len(run)} files)"
            batches.append((name, {
                "patches": patches,
                "summary": {"vm_patch_sync_merged_files": len(run)},
                "host": ",".join(sorted({str(p.get("host")) for _, p in run})),
                "exported_at": run[-1][1].get("exported_at"),
            }))
        run.clear()

    for name, payload in items:
        rekeys = any(_IDENTITY_FIELDS & set(upd) for upd in (payload.get("patches") or {}).values()
                     if isinstance(upd, dict))
        if rekeys:
            flush()
            batches.append((name, payload))
        else:
            run.append((name, payload))
    flush()
    return batches


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true",
                     help="pull and report what WOULD be applied; writes nothing, "
                          "moves nothing on the VM")
    ap.add_argument("--vm-host", default=DEFAULT_VM_HOST)
    ap.add_argument("--ssh-key", default=DEFAULT_SSH_KEY)
    ap.add_argument("--vm-export-dir", default=DEFAULT_VM_EXPORT_DIR)
    ap.add_argument("--local-scratch", default=None,
                     help="where to stage pulled files (default: a tmp dir under docs/../tmp)")
    ap.add_argument("--max-files", type=int, default=None,
                     help="cap how many export files to pull+apply this run (testing)")
    ap.add_argument("--merge", action="store_true",
                     help="replay all pulled files in as few board writes as possible (one, "
                          "unless a file re-keys rows) instead of one full write per file")
    ap.add_argument("--wait", type=float, default=0.0,
                     help="seconds to wait for the board lock at apply time (default: fail "
                          "fast, matching board_lock()'s own default). The pull and merge "
                          "above always run lock-free either way; only the apply loop takes "
                          "the lock, so this is the one knob that controls how patiently an "
                          "unattended caller waits its turn instead of losing the pull+merge "
                          "work on a busy board.")
    args = ap.parse_args()

    # Pause without touching cron: while this file exists the run does nothing and contacts
    # no VM. Unsynced export files stay on the VM and are picked up once it is removed. For a
    # planned step that changes row keys on both machines (2026-12-23).
    if STOP_FILE.exists():
        print(f"paused: {STOP_FILE} exists, nothing pulled or replayed")
        return 0

    docs = REPO / "docs"
    scratch = Path(args.local_scratch) if args.local_scratch else REPO / "tmp" / "vm_patch_sync"

    names = list_vm_exports(args.vm_host, args.ssh_key, args.vm_export_dir)
    if args.max_files is not None:
        names = names[: args.max_files]
    print(f"VM export files found: {len(names)}")
    if not names:
        print("nothing to sync")
        return 0

    pulled = pull_exports(args.vm_host, args.ssh_key, args.vm_export_dir, names, scratch)
    print(f"pulled {len(pulled)} file(s) to {scratch}")

    totals = {"files": 0, "patches": 0, "applied": 0, "not_found": 0,
              "duplicate_key_matches": 0, "unsafe_identity_skipped": 0}
    applied_any = False
    lock = contextlib.nullcontext() if args.dry_run else \
        board_lock(REPO, owner="sync_vm_patch_exports", wait=args.wait)
    items: list[tuple[str, dict]] = []
    for path in pulled:
        try:
            payload = json.loads(path.read_text())
        except Exception as exc:  # noqa: BLE001 - one malformed export must not kill the run
            print(f"  SKIP {path.name}: unreadable ({exc})")
            continue
        totals["files"] += 1
        totals["patches"] += len(payload.get("patches") or {})
        items.append((path.name, payload))
    if args.dry_run:
        lookup = board_raws_for_key(docs)
        for name, payload in items:
            _, dropped = drop_withheld(payload.get("patches") or {}, lookup)
            print(f"  {name}: {len(payload.get('patches') or {})} patch(es), "
                  f"exported_at={payload.get('exported_at')} host={payload.get('host')}"
                  + (f" withheld fields that would be dropped: {dict(dropped)}" if dropped else ""))
    batches = merge_payloads(items) if args.merge else items
    if args.merge:
        print(f"merged {len(items)} file(s) into {len(batches)} board write(s)")

    with lock:
        for name, payload in ([] if args.dry_run else batches):
            stats = apply_export(payload, docs, name)
            print(f"  {name}: applied={stats['applied']} not_found={stats['not_found']} "
                  f"dup={stats['duplicate_key_matches']} written={stats['written']}")
            totals["applied"] += stats["applied"]
            totals["not_found"] += stats["not_found"]
            totals["duplicate_key_matches"] += stats["duplicate_key_matches"]
            totals["unsafe_identity_skipped"] += len(stats.get("unsafe_identity_skipped") or [])
            if stats["written"]:
                applied_any = True

    print(f"=== totals === {totals}")

    if args.dry_run:
        print("dry run: nothing applied, nothing moved on the VM")
        return 0

    if not applied_any:
        print("no file actually wrote to the board (all empty/not_found) -- "
              "marking all pulled files synced anyway so they are not retried forever")
    mark_synced_on_vm(args.vm_host, args.ssh_key, args.vm_export_dir, names)
    print(f"marked {len(names)} VM-side file(s) as synced")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
