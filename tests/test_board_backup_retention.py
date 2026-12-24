import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "nbb", Path(__file__).resolve().parent.parent / "scripts" / "nightly_board_backup.py")
nbb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nbb)


def n(d):
    return f"board_nightly_{d}.db.gz"


def test_keeps_newest_and_monthly_and_never_touches_other_names():
    other = ["board_mac_20261223.db.gz", n("20260101") + ".partial", "restore_check.sh", ""]
    names = [n(d) for d in ("20261101", "20261102", "20261201", "20261202",
                            "20261203", "20261204", "20261205")]
    doomed = nbb.select_deletions(names + other, 3, 2, n("20261205"))
    assert doomed == [n("20261102"), n("20261202")]


def test_daily_only_and_just_written_survives():
    names = [n(f"202612{d:02d}") for d in range(1, 11)]
    doomed = nbb.select_deletions(names, 7, 0, names[0])
    assert doomed == names[1:3]


def test_shrunk_board_blocks_pruning():
    assert nbb.shrunk(0, None)
    assert nbb.shrunk(800_000, 1_000_000)
    assert not nbb.shrunk(950_000, 1_000_000)
    assert not nbb.shrunk(1_000_000, None)
