#!/usr/bin/env python3
"""Once a day: carry board rows the Mac has and a VM lacks to that VM's board.

Scrapers add rows on the Mac only and the VM syncs carry patches, never rows, so each VM's
board falls behind the Mac's (VM1 lacked 33,519 rows on 2026-12-24). This runs
scripts/sync_missing_rows.py for each VM, from the Mac:

  VM   keys     dump the VM board's keys                              (read only)
  Mac  export   the Mac rows whose key the VM lacks                   (read only)
  VM   apply    dry run: what would be appended, what is held         (read only)
  VM   backup   one checked copy of the VM board, replacing yesterday's
  VM   apply    under the board lock; undo file in data/undo/, copied back to the Mac

Append only, matched by dedupe key, never by row id. Nothing is scored, no tier is written, no
existing row is changed, no patch export is produced. One backup is kept per VM.

A VM is SKIPPED for the day, with a line in logs/daily_row_append_alerts.log, when anything is
in doubt: the VM cannot be reached, its copy of the tool differs from the Mac's, more rows are
missing than --max-rows, the disk cannot hold the backup, the lock is busy or refused, or any
step fails or reports numbers that do not add up. Rows the tool holds back (key differs, a
property signature already on the VM, a source keyed differently there) are counted every run
and alerted when their number rises.

  .venv/bin/python scripts/daily_row_append.py                  # both VMs, applies
  .venv/bin/python scripts/daily_row_append.py --target vm3 --dry-run

Started by ~/Library/LaunchAgents/com.highway.foreclosure.rowappend.plist. Single instance.
Stops by itself on EXPIRY; var/daily_row_append/STOP skips every run while it exists.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = "scripts/sync_missing_rows.py"
EXPIRY = dt.date(2027, 1, 16)
MAX_ROWS = 60_000
SSH_KEY = Path.home() / ".ssh" / "oracle_vm_correct"

TARGETS: dict[str, dict] = {
    # quiet_minutes: no board write in the first N minutes of the hour (VM1's hourly jobs)
    "vm1": {"host": "opc@129.146.168.104", "repo": "/home/opc/foreclosure-scraper-db",
            "board": "/home/opc/board.db", "py": ".venv/bin/python3.12", "quiet_minutes": 10},
    "vm3": {"host": "opc@137.131.50.151", "repo": "/home/opc/foreclosure-scraper",
            "board": "/home/opc/board.db", "py": ".venv/bin/python3.12", "quiet_minutes": 0},
}
REMOTE_DIR = "/home/opc/row_sync"
REMOTE_BACKUP = "/home/opc/board_backup_before_append.db"
LOCK_WAIT_S = 900
LOCK = f"sh scripts/with_board_lock.sh daily_row_append --wait {LOCK_WAIT_S} --"


class Doubt(Exception):
    """Something is not as expected: skip this machine today and say so."""


class Unknown(Exception):
    """The append was started and its outcome could not be read: rows may be on the board."""


class Ssh:
    """Commands and file copies against one VM. Tests swap in a local stand-in."""

    def __init__(self, t: dict):
        self.t = t
        self.opts = ["-i", str(SSH_KEY), "-o", "ConnectTimeout=20", "-o", "BatchMode=yes",
                     "-o", "ServerAliveInterval=30"]

    def run(self, cmd: str, timeout: int) -> subprocess.CompletedProcess:
        # the VM ends the step itself a little before we stop waiting: killing ssh here would
        # leave the remote command running
        full = (f"cd {shlex.quote(self.t['repo'])} && BOARD_DB={shlex.quote(self.t['board'])} "
                f"timeout -k 30 {max(30, timeout - 90)} bash -c {shlex.quote(cmd)}")
        return subprocess.run(["ssh", "-n", *self.opts, self.t["host"], full],
                              capture_output=True, text=True, timeout=timeout)

    def put(self, local: Path, remote: str, timeout: int = 1800) -> subprocess.CompletedProcess:
        return subprocess.run(["scp", "-q", *self.opts, str(local), f"{self.t['host']}:{remote}"],
                              capture_output=True, text=True, timeout=timeout)

    def get(self, remote: str, local: Path, timeout: int = 1800) -> subprocess.CompletedProcess:
        return subprocess.run(["scp", "-q", *self.opts, f"{self.t['host']}:{remote}", str(local)],
                              capture_output=True, text=True, timeout=timeout)


def _ok(step: str, p: subprocess.CompletedProcess) -> str:
    if p.returncode != 0:
        tail = " | ".join((p.stderr or p.stdout or "").strip().splitlines()[-3:])
        raise Doubt(f"{step} failed (exit {p.returncode}): {tail[:400]}")
    return p.stdout


def _json(step: str, text: str) -> dict:
    """The tool prints one JSON object, sometimes after a plain line."""
    i = text.find("{")
    try:
        return json.loads(text[i:]) if i >= 0 else {}
    except ValueError:
        raise Doubt(f"{step}: output is not the tool's JSON: {text.strip()[-200:]}") from None


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def sync_target(name: str, t: dict, conn, *, apply: bool, max_rows: int, work: Path,
                mac_board: Path, mac_py: str, undo_dir: Path, now=None, sleep=time.sleep) -> dict:
    """One VM, start to finish. Raises Doubt to skip it; returns the counts otherwise."""
    now = now or (lambda: dt.datetime.now(dt.timezone.utc))
    work.mkdir(parents=True, exist_ok=True)
    py, lock = t["py"], t.get("lock", LOCK)
    rdir = t.get("remote_dir", REMOTE_DIR)
    out: dict = {"target": name, "applied": False}

    md5 = "import hashlib,sys;print(hashlib.md5(open(sys.argv[1],'rb').read()).hexdigest())"
    there = _ok("tool check", conn.run(
        f"mkdir -p {rdir} && {py} -c {shlex.quote(md5)} {TOOL}", 120)).split()
    if not there or there[0] != _md5(ROOT / TOOL):
        raise Doubt(f"{TOOL} on {name} is not the Mac's copy; deploy it before this can run")

    _ok("keys", conn.run(f"{py} {TOOL} keys {rdir}/target_keys.jsonl.gz", 1800))
    keys, rows = work / "target_keys.jsonl.gz", work / "rows.jsonl.gz"
    _ok("fetch keys", conn.get(f"{rdir}/target_keys.jsonl.gz", keys))
    env = {**os.environ, **({"BOARD_DB": str(mac_board)} if mac_board else {})}
    exp = subprocess.run([mac_py, str(ROOT / TOOL), "export", str(keys), str(rows)],
                         capture_output=True, text=True, timeout=3600, env=env, cwd=str(ROOT))
    meta = _json("export", _ok("export", exp))
    out.update({k: meta.get(k) for k in ("source_rows", "target_rows", "missing_on_target_rows",
                                         "missing_on_target_keys", "only_on_target_rows",
                                         "uneven_keys", "uneven_extra_source_rows", "hold_sources")})
    missing = meta.get("missing_on_target_rows")
    if not isinstance(missing, int):
        raise Doubt("export gave no count of missing rows")
    src_n, tgt_n = meta.get("source_rows") or 0, meta.get("target_rows") or 0
    if not src_n or not tgt_n or src_n < 0.8 * tgt_n:
        raise Doubt(f"board sizes look wrong (Mac {src_n} rows, {name} {tgt_n}); is this the "
                    "live Mac board?")
    if missing == 0:
        out.update(to_append=0, held=0)
        return out
    if missing > max_rows:
        raise Doubt(f"{missing} rows missing on {name}, above the {max_rows} limit for one "
                    "unattended run; look before carrying them (--max-rows)")

    _ok("send rows", conn.put(rows, f"{rdir}/rows.jsonl.gz"))
    dry = _json("dry run", _ok("dry run", conn.run(
        f"{py} {TOOL} apply {rdir}/rows.jsonl.gz {rdir}/unused_undo.json", 3600)))
    todo = dry.get("to_append")
    if not isinstance(todo, int) or dry.get("written"):
        raise Doubt(f"dry run did not report a plan: {json.dumps(dry)[:300]}")
    out.update(to_append=todo, not_appended=dry.get("not_appended") or {},
               held_by_source=dry.get("held_by_source") or {},
               append_by_source=dry.get("append_by_source") or {},
               held=sum((dry.get("held_by_source") or {}).values()))
    if todo == 0 or not apply:
        return out

    bak = _json("backup", _ok("backup", conn.run(
        f"{py} {TOOL} backup {t.get('backup', REMOTE_BACKUP)}", 5400)))
    if bak.get("quick_check") != "ok" or not bak.get("rows"):
        raise Doubt(f"backup not confirmed: {json.dumps(bak)[:300]}")
    out["backup"] = {k: bak.get(k) for k in ("backup", "rows", "bytes")}

    # a quiet machine is written only between its quiet minutes and :40, so that the lock
    # wait (LOCK_WAIT_S) cannot carry the write into the next hour's quiet minutes
    quiet = int(t.get("quiet_minutes") or 0)
    while quiet and not (quiet <= now().minute < 40):
        sleep(30)
    stamp = now().strftime("%Y%m%dT%H%M%SZ")
    undo_name = f"append_missing_mac_rows_undo_{name}_{stamp}.json"
    undo_remote = f"{t['repo']}/data/undo/{undo_name}"
    try:
        p = conn.run(f"{lock} {py} {TOOL} apply {rdir}/rows.jsonl.gz data/undo/{undo_name} --apply",
                     LOCK_WAIT_S + 2700)
        if p.returncode in (75, 76):
            raise Doubt(f"board lock on {name} "
                        f"{'busy' if p.returncode == 75 else 'refused (memory)'}; "
                        "nothing appended, backup kept")
        res = _json("apply", _ok("apply", p))
        n, b, a = res.get("appended"), res.get("rows_before"), res.get("rows_after")
        if not all(isinstance(x, int) for x in (n, b, a)) or a != b + n:
            raise Unknown(f"apply reported numbers that do not add up: {json.dumps(res)[:300]}")
    except Doubt as e:
        if "board lock on" in str(e):
            raise
        raise Unknown(f"{e}; if rows were appended the undo file is {undo_remote}") from None
    except subprocess.TimeoutExpired:
        raise Unknown(f"apply did not answer in time; if rows were appended the undo file is "
                      f"{undo_remote}") from None
    out.update(applied=n > 0, appended=n, rows_before=res.get("rows_before"),
               rows_after=res.get("rows_after"), id_range=res.get("id_range"),
               not_appended=res.get("not_appended") or {},
               held_by_source=res.get("held_by_source") or {},
               held=sum((res.get("held_by_source") or {}).values()))
    if n:
        out["undo"] = undo_remote
        undo_dir.mkdir(parents=True, exist_ok=True)
        got = conn.get(out["undo"], undo_dir / undo_name)
        out["undo_copy"] = str(undo_dir / undo_name) if got.returncode == 0 else None
    return out


def run(names: list[str], *, apply: bool, max_rows: int = MAX_ROWS, root: Path = ROOT,
        targets: dict | None = None, connect=Ssh, mac_board: Path | None = None,
        mac_py: str | None = None, today=None, now=None, sleep=time.sleep) -> int:
    targets = targets or TARGETS
    state_dir = root / "var" / "daily_row_append"
    state_dir.mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(exist_ok=True)
    log_path, alert_path = root / "logs" / "daily_row_append.log", root / "logs" / "daily_row_append_alerts.log"

    def stamp() -> str:
        return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def log(msg: str) -> None:
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"{stamp()} {msg}\n")
        print(msg, flush=True)

    def alert(msg: str) -> None:
        with open(alert_path, "a", encoding="utf-8") as f:
            f.write(f"{stamp()} {msg}\n")
        log(f"ALERT {msg}")

    if (today or dt.date.today)() >= EXPIRY:
        log(f"expired ({EXPIRY}); nothing done")
        return 0
    if (state_dir / "STOP").exists():
        log("stop file present; nothing done")
        return 0
    lock_f = open(state_dir / "run.lock", "w")
    try:
        fcntl.flock(lock_f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another run holds var/daily_row_append/run.lock; nothing done")
        return 0

    state_path = state_dir / "state.json"
    try:
        state = json.loads(state_path.read_text())
    except (OSError, ValueError):
        state = {}
    bad = 0
    for name in names:
        t = targets[name]
        try:
            res = sync_target(name, t, connect(t), apply=apply, max_rows=max_rows,
                              work=state_dir / name, mac_board=mac_board,
                              mac_py=mac_py or str(root / ".venv" / "bin" / "python"),
                              undo_dir=root / "data" / "undo", now=now, sleep=sleep)
        except Doubt as e:
            bad += 1
            alert(f"{name}: SKIPPED, nothing appended: {e}")
            continue
        except subprocess.TimeoutExpired as e:
            bad += 1
            alert(f"{name}: SKIPPED, a step timed out after {e.timeout}s; check the VM's board "
                  "and data/undo/ before the next run")
            continue
        except Unknown as e:
            bad += 1
            alert(f"{name}: STATE UNKNOWN, rows may have been appended: {e}")
            continue
        except Exception as e:  # noqa: BLE001 - one machine's failure must not hide the other's
            bad += 1
            alert(f"{name}: SKIPPED on an unexpected error ({type(e).__name__}: {e}); check "
                  "the VM's data/undo/ for a file from this run")
            continue
        log(f"{name}: {'APPLY' if apply else 'DRY RUN'} {json.dumps(res, sort_keys=True)}")
        if res.get("applied") and not res.get("undo_copy"):
            alert(f"{name}: {res['appended']} rows appended but the undo file was not copied "
                  f"to the Mac; it is on the VM at {res['undo']}")
        held, was = res.get("held", 0), (state.get(name) or {}).get("held", 0)
        if held > was:
            alert(f"{name}: {held} rows held back, not appended (was {was}): "
                  f"{json.dumps(res.get('held_by_source'))[:300]}")
        if apply:
            state[name] = {"held": held, "at": stamp(), "appended": res.get("appended", 0),
                           "rows_after": res.get("rows_after") or res.get("target_rows")}
    if apply:
        state_path.write_text(json.dumps(state, indent=1))
    return 1 if bad else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", action="append", choices=sorted(TARGETS))
    ap.add_argument("--dry-run", action="store_true", help="stop after each VM's dry run")
    ap.add_argument("--max-rows", type=int, default=MAX_ROWS)
    a = ap.parse_args(argv)
    return run(a.target or sorted(TARGETS), apply=not a.dry_run, max_rows=a.max_rows)


if __name__ == "__main__":
    sys.exit(main())
