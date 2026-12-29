#!/usr/bin/env python3
"""Nightly off-machine backup of board.db.

snapshot (sqlite backup API) -> integrity_check -> gzip -> copy to each host in
~/.config/board_backup.json -> verify sha256 -> prune old nightlies.
Once a week one copy is decompressed on the remote host, quick_check'ed and
row-counted.

The board lock is not taken: the DB is in WAL mode, so a single-step backup is a
consistent read snapshot and writers carry on.

Only files named board_nightly_YYYYMMDD.db.gz are ever pruned. Failures write a
log line, a macOS notification and logs/board_backup_FAILED (removed by the
next fully successful run). Never loads listings into memory.
"""
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "board.db"
LOG = ROOT / "logs" / "board_backup.log"
MARKER = ROOT / "logs" / "board_backup_FAILED"
WORK = Path.home() / ".board_backup_work"
CONFIG = Path.home() / ".config" / "board_backup.json"
REMOTE_DIR = "mac_board_backups"
NAME_RE = re.compile(r"board_nightly_(\d{8})\.db\.gz")
LOCAL_FREE_MARGIN = 5 * 1024**3
RESTORE_EVERY_DAYS = 7
SHRINK_LIMIT = 0.9  # fewer rows than this share of the last good run: nothing is pruned

FAILURES = []


def log(msg):
    line = f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def alert(msg):
    FAILURES.append(msg)
    log(f"ALERT {msg}")
    with MARKER.open("a") as fh:
        fh.write(f"{dt.datetime.now().isoformat(timespec='seconds')} {msg}\n")
    try:
        subprocess.run(
            ["osascript", "-e", "on run argv", "-e",
             'display notification (item 1 of argv) with title "Board backup FAILED"',
             "-e", "end run", msg[:200]],
            check=False, capture_output=True, timeout=30)
    except Exception as exc:  # noqa: BLE001 -- a stuck notification must not stop the backup
        log(f"notification failed: {exc}")


def select_deletions(names, keep_daily, keep_monthly, just_written):
    """Names to delete. Anything not matching the nightly pattern is never returned.

    Kept: the newest keep_daily, plus the first backup of each of the newest
    keep_monthly calendar months, plus the file just written.
    """
    dated = sorted(n for n in names if NAME_RE.fullmatch(n))
    keep = set(dated[-keep_daily:]) if keep_daily > 0 else set()
    first_of_month = {}
    for n in dated:
        first_of_month.setdefault(NAME_RE.fullmatch(n).group(1)[:6], n)
    if keep_monthly > 0:
        keep.update(first_of_month[m] for m in sorted(first_of_month)[-keep_monthly:])
    keep.add(just_written)
    return [n for n in dated if n not in keep]


def shrunk(rows, last_rows):
    """True when the board looks damaged, so older backups must not be rotated out."""
    return rows <= 0 or (last_rows is not None and rows < last_rows * SHRINK_LIMIT)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Target:
    def __init__(self, cfg):
        self.__dict__.update(cfg)
        self.host = None

    def _opts(self, host):
        return ["-i", os.path.expanduser(self.key), "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=30",
                "-o", "ServerAliveCountMax=10",
                "-o", f"HostKeyAlias={self.hosts[0]}"]

    def ssh(self, cmd, timeout=600, stdin=None):
        r = subprocess.run(["ssh", *self._opts(self.host), f"{self.user}@{self.host}", cmd],
                           input=stdin, capture_output=True, text=True, timeout=timeout)
        if r.returncode:
            raise RuntimeError(f"ssh rc={r.returncode}: {r.stderr.strip()[-200:]}")
        return r.stdout

    def connect(self):
        errors = []
        for host in self.hosts:
            self.host = host
            try:
                # also drop our own half-copies left by a run that was killed or slept
                self.ssh(f"mkdir -p {REMOTE_DIR} && chmod 700 {REMOTE_DIR} && "
                         f"find {REMOTE_DIR} -maxdepth 1 -type f -mtime +0 "
                         f"-name 'board_nightly_????????.db.gz.partial' -delete", timeout=60)
                return
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{host}: {exc}")
        self.host = None
        raise RuntimeError("unreachable: " + "; ".join(errors))

    def free_bytes(self):
        return int(self.ssh(f"df -Pk {REMOTE_DIR} | awk 'NR==2{{print $4}}'").strip()) * 1024

    def upload(self, path, name, digest):
        part = f"{REMOTE_DIR}/{name}.partial"
        try:
            r = subprocess.run(["scp", "-q", *self._opts(self.host), str(path),
                                f"{self.user}@{self.host}:{part}"],
                               capture_output=True, text=True, timeout=4 * 3600)
            if r.returncode:
                raise RuntimeError(f"scp rc={r.returncode}: {r.stderr.strip()[-200:]}")
            out = self.ssh(f"if command -v sha256sum >/dev/null; then sha256sum {part}; "
                           f"else shasum -a 256 {part}; fi", timeout=1800)
            if out.split()[0] != digest:
                raise RuntimeError("checksum mismatch")
            self.ssh(f"chmod 600 {part} && mv -f {part} {REMOTE_DIR}/{name}")
        except BaseException:
            try:
                self.ssh(f"rm -f -- {part}", timeout=60)
            except Exception:  # noqa: BLE001
                pass
            raise

    def prune(self, name):
        names = self.ssh(f"ls -1 {REMOTE_DIR}").split("\n")
        doomed = select_deletions(names, self.keep_daily, self.keep_monthly, name)
        for old in doomed:  # each matched NAME_RE, so safe to put in a command
            self.ssh(f"rm -f -- {REMOTE_DIR}/{old}")
            log(f"{self.name}: pruned {old}")


RESTORE_PY = r'''
import glob, gzip, json, os, shutil, sqlite3, sys, tempfile, time
d = os.path.expanduser("~/mac_board_backups")
for f in glob.glob(os.path.join(d, "restore_tmp_*")):
    if time.time() - os.path.getmtime(f) > 86400:
        os.remove(f)
name, need = sys.argv[1], int(sys.argv[2])
if shutil.disk_usage(d).free < need:
    sys.exit("not enough free space for restore test")
fd, tmp = tempfile.mkstemp(prefix="restore_tmp_", suffix=".db", dir=d)
try:
    with gzip.open(os.path.join(d, name), "rb") as src, os.fdopen(fd, "wb") as out:
        shutil.copyfileobj(src, out, 8 << 20)
    c = sqlite3.connect("file:" + tmp + "?mode=ro", uri=True)
    qc = c.execute("pragma quick_check").fetchone()[0]
    rows = c.execute("select count(*) from listings").fetchone()[0]
    c.close()
    print(json.dumps({"quick_check": qc, "rows": rows}))
finally:
    for p in (tmp, tmp + "-wal", tmp + "-shm", tmp + "-journal"):
        if os.path.exists(p):
            os.remove(p)
'''


def copy_roll_snapshots(target, root=None):
    """Send the dated tax-roll snapshots (scripts/snapshot_tax_rolls.py) the target does not hold.
    They never change once written, so a name already there is not sent again, and prune()
    never touches them (it matches board_nightly_* files only)."""
    root = root or ROOT / "data" / "roll_snapshots"
    if not root.is_dir():
        return 0
    held = set(target.ssh(f"mkdir -p {REMOTE_DIR}/roll_snapshots && "
                          f"cd {REMOTE_DIR} && find roll_snapshots -type f").split())
    sent = 0
    for path in sorted(root.rglob("*")):
        name = "roll_snapshots/" + path.relative_to(root).as_posix()
        if not path.is_file() or name in held or not re.fullmatch(r"[A-Za-z0-9_./-]+(\.gz|\.json)", name):
            continue
        target.ssh(f"mkdir -p {REMOTE_DIR}/{name.rsplit('/', 1)[0]}")
        target.upload(path, name, sha256(path))
        sent += 1
    return sent


def restore_test(target, name, need, rows):
    t0 = time.time()
    out = target.ssh(f"python3 - {name} {need}", timeout=3 * 3600, stdin=RESTORE_PY)
    res = json.loads(out.strip().splitlines()[-1])
    if res["quick_check"] != "ok" or res["rows"] != rows:
        raise RuntimeError(f"bad restore {res}, expected rows={rows}")
    log(f"restore test OK on {target.name}: quick_check=ok rows={res['rows']} ({time.time()-t0:.0f}s)")


def snapshot(dst_path, tries=5, wait=60):
    """Snapshot the board, retrying: on 2026-12-27 one momentary "unable to open database
    file" cost the whole night's backup."""
    for attempt in range(1, tries + 1):
        try:
            return _snapshot_once(dst_path)
        except sqlite3.OperationalError as exc:
            if attempt == tries:
                raise
            log(f"snapshot attempt {attempt}/{tries} failed ({exc}); retrying in {wait}s")
            dst_path.unlink(missing_ok=True)
            time.sleep(wait)


def _snapshot_once(dst_path):
    src = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=600)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)  # one step: one consistent read snapshot
        dst.execute("pragma journal_mode=delete")
        check = dst.execute("pragma integrity_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"integrity_check: {check[:200]}")
        return dst.execute("select count(*) from listings").fetchone()[0]
    finally:
        dst.close()
        src.close()


def clean_work(keep=None):
    for p in WORK.iterdir():
        if p.name.startswith("board_nightly_") and p != keep:
            p.unlink()


def run():
    force_restore = "--restore-test" in sys.argv
    t_start = time.time()
    targets = [Target(c) for c in json.loads(CONFIG.read_text())["targets"]]
    clean_work()
    size = DB.stat().st_size
    free = shutil.disk_usage(WORK).free
    need = int(size * 1.3) + LOCAL_FREE_MARGIN
    if free < need:
        alert(f"skipped: Mac free {free/1e9:.0f} GB < needed {need/1e9:.0f} GB")
        return
    ready = []
    for t in targets:
        try:
            t.connect()
            have = t.free_bytes()
            if have < t.min_free_gb * 1024**3:
                raise RuntimeError(f"low disk, {have/1e9:.0f} GB free")
            ready.append(t)
        except Exception as exc:  # noqa: BLE001
            alert(f"{t.name} skipped: {exc}")
    if not ready:
        alert("skipped: no destination usable")
        return

    name = f"board_nightly_{dt.date.today():%Y%m%d}.db.gz"
    snap = WORK / name[:-3]
    gz = WORK / name
    t0 = time.time()
    rows = snapshot(snap)
    snap_size = snap.stat().st_size
    log(f"snapshot+integrity_check ok: {snap_size/1e9:.2f} GB, {rows} rows ({time.time()-t0:.0f}s)")
    t0 = time.time()
    with gz.open("wb") as out:
        subprocess.run(["/usr/bin/gzip", "-c", str(snap)], stdout=out, check=True, timeout=3 * 3600)
    snap.unlink()
    digest = sha256(gz)
    gz_size = gz.stat().st_size
    log(f"gzip: {gz_size/1e9:.2f} GB ({time.time()-t0:.0f}s) sha256={digest[:16]}")

    state_file = WORK / "state.json"
    state = json.loads(state_file.read_text()) if state_file.exists() else {}
    keep_all = shrunk(rows, state.get("last_rows"))
    if keep_all:
        alert(f"board has {rows} rows, last good backup had {state.get('last_rows')}: nothing "
              f"pruned. If expected, remove last_rows from {state_file}")

    verified = []
    for t in ready:
        t0 = time.time()
        try:
            if t.free_bytes() < gz_size + 5 * 1024**3:
                raise RuntimeError("low disk for this file")
            t.upload(gz, name, digest)
            log(f"{t.name}: copied and sha256 verified ({time.time()-t0:.0f}s)")
            verified.append(t)
        except Exception as exc:  # noqa: BLE001
            alert(f"{t.name} copy failed: {exc}")
            continue
        if keep_all:
            continue
        try:
            t.prune(name)
        except Exception as exc:  # noqa: BLE001
            alert(f"{t.name} prune failed: {exc}")

    for t in verified:
        try:
            log(f"{t.name}: {copy_roll_snapshots(t)} new roll snapshot file(s)")
        except Exception as exc:  # noqa: BLE001
            alert(f"{t.name} roll snapshot copy failed: {exc}")

    # Keep the local gz only if nothing off-machine has it.
    if verified:
        gz.unlink()

    if verified and not keep_all:
        state["last_rows"] = rows
        state_file.write_text(json.dumps(state))
    last = state.get("last_restore_ok")
    due = not last or (dt.date.today() - dt.date.fromisoformat(last)).days >= RESTORE_EVERY_DAYS
    if verified and (due or force_restore):
        try:
            restore_test(verified[0], name, int(snap_size * 1.2), rows)
            state["last_restore_ok"] = dt.date.today().isoformat()
            state_file.write_text(json.dumps(state))
        except Exception as exc:  # noqa: BLE001
            alert(f"restore test failed on {verified[0].name}: {exc}")

    log(f"done: verified on {[t.name for t in verified]} total {time.time()-t_start:.0f}s")


def main():
    WORK.mkdir(mode=0o700, exist_ok=True)
    lock = (WORK / "run.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another backup run is active, exiting")
        return 0
    os.umask(0o077)
    log("=== board backup start ===")

    def killed(signum, _frame):  # logout/shutdown/bootout: alert instead of dying silently
        raise SystemExit(f"signal {signum}")

    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, killed)
    try:
        run()
    except BaseException as exc:  # noqa: BLE001
        alert(f"crashed: {type(exc).__name__}: {exc}")
    if FAILURES:
        return 1
    MARKER.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    if set(sys.argv[1:]) - {"--restore-test"}:
        print(__doc__)
        sys.exit(2)
    sys.exit(main())
