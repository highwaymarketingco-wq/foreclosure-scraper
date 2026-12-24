"""scripts/daily_row_append.py: the once-a-day run that carries Mac rows a VM lacks, with a
backup, an undo file, and a skip-and-alert on anything in doubt. The VM is a second board and
a second checkout directory on this machine; ssh and scp are replaced by a local stand-in."""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

REPO = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


D = _load("daily_row_append")
T = _load("sync_missing_rows")


def _rec(i: int, **kw) -> dict:
    base = dict(source="src.a", source_url=f"https://example.test/u{i}",
                listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
                parcel_id=f"{1000 + i}", street_address=f"{i + 1} Main St", zip_code="28052",
                raw={"note": i})
    base.update(kw)
    return wa._to_dict(Listing(**base))


def _board(path: Path, recs: list[dict]):
    conn = board_db.connect(path)
    with board_db.closing(conn):
        shared = board_db._Shared(conn)
        with board_db.write_txn(conn):
            for r in recs:
                board_db._insert(conn, json.loads(json.dumps(r, default=str)), shared)


def _rows(path: Path) -> list[tuple]:
    conn = board_db.connect(path)
    with board_db.closing(conn):
        return conn.execute("SELECT id, dedupe_key, doc FROM listings ORDER BY id").fetchall()


class Local:
    """Stands in for ssh/scp: the 'VM' is t['repo'] on this machine."""
    fail: dict = {}

    def __init__(self, t):
        self.t = t

    def run(self, cmd, timeout):
        for needle, rc in self.fail.items():
            if needle in cmd:
                return subprocess.CompletedProcess(cmd, rc, "", "made to fail")
        env = {"BOARD_DB": self.t["board"], "BOARD_DB_NO_MARKER": "1",
               "PYTHONPATH": str(REPO / "src"), "PATH": "/usr/bin:/bin"}
        return subprocess.run(["bash", "-c", cmd], cwd=self.t["repo"], env=env,
                              capture_output=True, text=True, timeout=timeout)

    def put(self, local, remote, timeout=0):
        shutil.copy(local, remote)
        return subprocess.CompletedProcess("put", 0, "", "")

    def get(self, remote, local, timeout=0):
        shutil.copy(remote, local)
        return subprocess.CompletedProcess("get", 0, "", "")


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    """A Mac root with a board, and one VM checkout with its own board holding fewer rows."""
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    monkeypatch.setenv("PYTHONPATH", str(REPO / "src"))
    mac, vm = tmp_path / "mac", tmp_path / "vm"
    (vm / "scripts").mkdir(parents=True)
    mac.mkdir()
    shutil.copy(REPO / "scripts" / "sync_missing_rows.py", vm / "scripts")
    (vm / "src").symlink_to(REPO / "src")
    recs = [_rec(i) for i in range(6)]
    _board(mac / "board.db", recs)
    _board(vm / "board.db", [_rec(40), recs[0], recs[1]])          # ids differ from the Mac's
    t = {"host": "-", "repo": str(vm), "board": str(vm / "board.db"), "py": sys.executable,
         "quiet_minutes": 0, "lock": "", "remote_dir": str(vm / "row_sync"),
         "backup": str(vm / "backup.db")}
    Local.fail = {}

    def go(**kw):
        args = dict(apply=True, root=mac, targets={"vm": t}, connect=Local,
                    mac_board=mac / "board.db", mac_py=sys.executable)
        args.update(kw)
        return D.run(["vm"], **args)
    return mac, vm, go


def _alerts(mac):
    p = mac / "logs" / "daily_row_append_alerts.log"
    return p.read_text() if p.exists() else ""


def test_missing_rows_reach_the_vm_with_a_backup_and_an_undo_file_on_both_machines(fleet):
    mac, vm, go = fleet
    before = _rows(vm / "board.db")
    assert go() == 0
    after = _rows(vm / "board.db")
    assert after[:3] == before and len(after) == 7                  # append only
    assert {k for _, k, _ in after} >= {k for _, k, _ in _rows(mac / "board.db")}
    assert len(_rows(vm / "backup.db")) == 3                        # the board as it was
    undo_vm = list((vm / "data" / "undo").glob("append_missing_mac_rows_undo_vm_*.json"))
    undo_mac = list((mac / "data" / "undo").glob("append_missing_mac_rows_undo_vm_*.json"))
    assert len(undo_vm) == 1 and [p.name for p in undo_mac] == [undo_vm[0].name]
    assert [u["id"] for u in json.loads(undo_vm[0].read_text())["appended"]] == [4, 5, 6, 7]
    assert _alerts(mac) == ""
    # the next day: nothing missing, no new backup, no new undo file
    (vm / "backup.db").unlink()
    assert go() == 0
    assert len(_rows(vm / "board.db")) == 7 and not (vm / "backup.db").exists()
    assert len(list((vm / "data" / "undo").iterdir())) == 1


def test_a_dry_run_reports_counts_and_writes_nothing(fleet):
    mac, vm, go = fleet
    before = _rows(vm / "board.db")
    assert go(apply=False) == 0
    assert _rows(vm / "board.db") == before
    assert not (vm / "backup.db").exists() and not (vm / "data").exists()
    line = (mac / "logs" / "daily_row_append.log").read_text()
    assert "DRY RUN" in line and '"to_append": 4' in line and '"missing_on_target_rows": 4' in line


def test_a_vm_with_another_copy_of_the_tool_is_skipped_with_an_alert(fleet):
    mac, vm, go = fleet
    with open(vm / "scripts" / "sync_missing_rows.py", "a") as f:
        f.write("\n# local edit\n")
    assert go() == 1
    assert len(_rows(vm / "board.db")) == 3 and "is not the Mac's copy" in _alerts(mac)


def test_more_missing_rows_than_the_limit_is_skipped_with_an_alert(fleet):
    mac, vm, go = fleet
    assert go(max_rows=3) == 1
    assert len(_rows(vm / "board.db")) == 3 and "above the 3 limit" in _alerts(mac)
    assert not (vm / "backup.db").exists()


@pytest.mark.parametrize("needle,rc,words", [
    (" backup ", 1, "backup failed"),
    ("--apply", 75, "board lock on vm busy"),
    ("--apply", 76, "refused (memory)"),
    (" keys ", 255, "keys failed"),
])
def test_a_failed_step_skips_the_vm_and_appends_nothing(fleet, needle, rc, words):
    mac, vm, go = fleet
    Local.fail = {needle: rc}
    assert go() == 1
    assert len(_rows(vm / "board.db")) == 3 and words in _alerts(mac)
    assert not (vm / "data").exists()


def test_held_rows_are_alerted_when_their_number_rises_and_not_again(fleet):
    mac, vm, go = fleet
    # the VM already holds this address under another parcel number: held by its signature
    _board(vm / "board.db", [_rec(5, parcel_id="9999")])
    assert go() == 0
    assert len(_rows(vm / "board.db")) == 7                         # 3 of the 4 appended
    assert _alerts(mac).count("1 rows held back") == 1
    assert go() == 0
    assert _alerts(mac).count("held back") == 1


def test_stop_file_expiry_and_a_second_instance_do_nothing(fleet):
    mac, vm, go = fleet
    (mac / "var" / "daily_row_append").mkdir(parents=True)
    (mac / "var" / "daily_row_append" / "STOP").touch()
    assert go() == 0 and len(_rows(vm / "board.db")) == 3
    (mac / "var" / "daily_row_append" / "STOP").unlink()
    assert go(today=lambda: D.EXPIRY) == 0 and len(_rows(vm / "board.db")) == 3
    import fcntl
    with open(mac / "var" / "daily_row_append" / "run.lock", "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert go() == 0 and len(_rows(vm / "board.db")) == 3
    assert _alerts(mac) == ""


def test_the_write_waits_out_the_quiet_minutes_of_the_hour(fleet):
    mac, vm, go = fleet
    clock = [dt.datetime(2026, 12, 25, 10, 58, 30, tzinfo=dt.timezone.utc)]
    naps = []

    def nap(s):
        naps.append(s)
        clock[0] += dt.timedelta(seconds=s)
    t = {"host": "-", "repo": str(vm), "board": str(vm / "board.db"), "py": sys.executable,
         "quiet_minutes": 10, "lock": "", "remote_dir": str(vm / "row_sync"),
         "backup": str(vm / "backup.db")}
    assert go(targets={"vm": t}, now=lambda: clock[0], sleep=nap) == 0
    assert naps == [30] * 23 and clock[0].minute == 10 and len(_rows(vm / "board.db")) == 7


def test_backup_keeps_one_copy_and_refuses_when_the_disk_cannot_hold_it(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_DB_NO_MARKER", "1")
    db = tmp_path / "board.db"
    _board(db, [_rec(0), _rec(1)])
    monkeypatch.setenv(board_db.ENV, str(db))
    dest = tmp_path / "bak" / "b.db"
    assert T.backup_board(dest, spare_gb=0)["rows"] == 2
    _board(db, [_rec(2)])
    out = T.backup_board(dest, spare_gb=0)
    assert out["rows"] == 3 and out["quick_check"] == "ok"
    assert sorted(p.name for p in dest.parent.iterdir()) == ["b.db"]     # one file, no leftovers
    with pytest.raises(RuntimeError, match="not enough disk"):
        T.backup_board(dest, spare_gb=10 ** 9)
    assert len(_rows(dest)) == 3                                         # old copy kept


def test_a_failure_after_the_append_started_is_reported_as_unknown_not_as_nothing_written(fleet):
    mac, vm, go = fleet
    Local.fail = {"--apply": 255}                      # the connection dropped mid-apply
    assert go() == 1
    a = _alerts(mac)
    assert "STATE UNKNOWN" in a and "nothing appended" not in a and "data/undo/" in a


def test_an_unexpected_error_on_one_vm_is_alerted_and_the_next_vm_still_runs(fleet):
    mac, vm, go = fleet
    t = {"host": "-", "repo": str(vm), "board": str(vm / "board.db"), "py": sys.executable,
         "quiet_minutes": 0, "lock": "", "remote_dir": str(vm / "row_sync"),
         "backup": str(vm / "backup.db")}
    broken = dict(t, py="/no/such/python", repo=str(vm / "missing"))
    assert D.run(["a", "b"], apply=True, root=mac, targets={"a": broken, "b": t}, connect=Local,
                 mac_board=mac / "board.db", mac_py=sys.executable) == 1
    assert "a: SKIPPED" in _alerts(mac) and len(_rows(vm / "board.db")) == 7


def test_a_mac_board_much_smaller_than_the_vm_board_is_not_trusted(fleet, tmp_path):
    mac, vm, go = fleet
    _board(vm / "board.db", [_rec(i) for i in range(100, 140)])
    assert go() == 1 and "board sizes look wrong" in _alerts(mac)
    assert len(_rows(vm / "board.db")) == 43
