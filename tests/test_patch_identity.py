"""A backfill must not look up rows whose save is always refused, and a supervised
loop must rest once a pass has nothing left to look up."""
from __future__ import annotations

import time
from collections import Counter

from foreclosure_scraper.patch_identity import (
    mark_idle, resting, select_patchable, unpatchable_keys,
)

SHARED_URL = "https://example-so-sc.zuercherportal.com/"


def _row(**kw):
    base = {"state": "SC", "county": "Laurens", "parcel_id": None, "street_address": None,
            "zip_code": None, "case_number": None, "source_url": None, "listing_type": "jail",
            "raw": {}}
    base.update(kw)
    return base


def test_unpatchable_keys_are_weak_and_shared():
    counts = Counter({"url:https://a/": 3, "url:https://b/": 1,
                      "parcel:SC:laurens:123": 2})
    assert unpatchable_keys(counts) == {"url:https://a/"}


def test_shared_url_rows_are_never_selected():
    rows = [
        _row(source_url=SHARED_URL, raw={"owner_mailing": {"name": "A"}}),
        _row(source_url=SHARED_URL, raw={"owner_mailing": {"name": "B"}}),
        _row(source_url="https://only-one.example/", raw={"owner_mailing": {"name": "C"}}),
        _row(parcel_id="123-45", raw={"owner_mailing": {"name": "D"}, "other": 1}),
    ]
    keyed, before, dropped = select_patchable(
        rows, ("SC",), ("owner_mailing", "incarceration"), ("incarceration",))
    assert dropped == 1
    assert f"url:{SHARED_URL}" not in keyed
    assert "url:https://only-one.example/" in keyed
    parcel_key = next(k for k in keyed if k.startswith("parcel:"))
    assert keyed[parcel_key].raw == {"owner_mailing": {"name": "D"}}
    assert set(before) == set(keyed)


def test_a_key_shared_with_another_state_is_still_left_out():
    """The save step counts matches over the whole board, so the selection must too."""
    rows = [
        _row(source_url=SHARED_URL),
        _row(source_url=SHARED_URL, state="NC", county="Wake"),
    ]
    keyed, _before, dropped = select_patchable(rows, ("SC",), (), ("incarceration",))
    assert keyed == {} and dropped == 1


def test_strong_keys_seen_twice_stay_selected():
    rows = [_row(parcel_id="9-9"), _row(parcel_id="9-9")]
    keyed, _before, dropped = select_patchable(rows, ("SC",), (), ("incarceration",))
    assert dropped == 0 and len(keyed) == 1


def test_idle_marker_rests_then_expires(tmp_path):
    marker = tmp_path / "logs" / "lane.idle"
    assert not resting(marker, 6)
    mark_idle(marker, idle=True)
    assert resting(marker, 6)
    assert not resting(marker, 6, now=time.time() + 7 * 3600)
    mark_idle(marker, idle=False)
    assert not marker.exists() and not resting(marker, 6)


# ---- one lane on several machines ---------------------------------------------------------
import importlib.util  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402

from foreclosure_scraper.patch_identity import (  # noqa: E402
    in_shard, load_key_file, machine_shard, parse_shard,
)

KEYS = [f"parcel:NC:wake:{n}" for n in range(2000)]


def test_shards_are_disjoint_and_cover_every_row():
    a = {k for k in KEYS if in_shard(k, (0, 2))}
    b = {k for k in KEYS if in_shard(k, (1, 2))}
    assert a and b and not (a & b)
    assert a | b == set(KEYS)
    assert 800 < len(a) < 1200          # roughly half each


def test_no_shard_takes_every_row():
    assert all(in_shard(k, None) for k in KEYS[:50])


def test_parse_shard_rejects_nonsense():
    assert parse_shard("1/2") == (1, 2) and parse_shard("") is None and parse_shard(None) is None
    for bad in ("2/2", "-1/2", "x", "1/0"):
        with pytest.raises(ValueError):
            parse_shard(bad)


def test_machine_shard_order_cli_then_env_then_file(tmp_path, monkeypatch):
    monkeypatch.delenv("BOARD_SHARD", raising=False)
    assert machine_shard(tmp_path) is None
    (tmp_path / "var").mkdir()
    (tmp_path / "var" / "board_shard").write_text("1/2\n")
    assert machine_shard(tmp_path) == (1, 2)
    monkeypatch.setenv("BOARD_SHARD", "0/3")
    assert machine_shard(tmp_path) == (0, 3)
    assert machine_shard(tmp_path, "2/3") == (2, 3)
    monkeypatch.delenv("BOARD_SHARD")
    (tmp_path / "var" / "board_shard.gis_attrs").write_text("0/2\n")
    assert machine_shard(tmp_path, lane="gis_attrs") == (0, 2)     # the lane's own file wins
    assert machine_shard(tmp_path, lane="comps") == (1, 2)         # other lanes: the shared file


def test_two_machines_never_take_the_same_gis_row(tmp_path):
    """The board-wide GIS lane on two machines, each with its shard and the other's
    finished list, shares no row; and a row either machine already queried is not taken."""
    spec = importlib.util.spec_from_file_location(
        "gis_boardwide_shard",
        Path(__file__).resolve().parent.parent / "scripts" / "backfill_gis_attrs_boardwide.py")
    gis = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gis)

    done_by_vm1 = set(KEYS[:300])            # VM1 queried these before the split
    f = tmp_path / "done.txt"
    f.write_text("\n".join(sorted(done_by_vm1)) + "\n")
    assert load_key_file(f) == done_by_vm1 and load_key_file(tmp_path / "missing.txt") == set()

    vm1 = {k for k in KEYS if gis.takes_row(k, (0, 2), set())}
    vm3 = {k for k in KEYS if gis.takes_row(k, (1, 2), load_key_file(f))}
    assert not (vm1 & vm3)
    assert not (vm3 & done_by_vm1)
    # every row is either taken by one machine or was already done
    assert vm1 | vm3 | done_by_vm1 == set(KEYS)


@pytest.mark.parametrize("script,marker,argv", [
    ("backfill_incarceration.py", "backfill_incarceration_SC.idle", ["--state", "SC", "--allow-large"]),
    ("backfill_bop_federal.py", "backfill_bop_federal.idle", ["--allow-large"]),
    ("backfill_tax_aging.py", "backfill_tax_aging.idle", []),
    ("backfill_qpaybill_multiyear_sweep.py", "backfill_qpaybill_multiyear_sweep.idle", ["--allow-large"]),
])
def test_a_resting_lane_exits_before_reading_the_board(tmp_path, monkeypatch, capsys,
                                                       script, marker, argv):
    """After an empty pass the loop's next runs must cost nothing: no board read, no lookup."""
    spec = importlib.util.spec_from_file_location(
        "resting_" + script[:-3], Path(__file__).resolve().parent.parent / "scripts" / script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    def boom(*_a, **_k):
        raise AssertionError("a resting lane read the board")

    monkeypatch.setattr(mod, "REPO", tmp_path)
    monkeypatch.setattr(mod, "iter_board_rows", boom, raising=False)
    mark_idle(tmp_path / "logs" / marker, idle=True)
    monkeypatch.setattr("sys.argv", [script, *argv])
    assert mod.main() == 0
    assert "resting" in capsys.readouterr().out


def test_a_row_no_pass_can_finish_rests_then_gets_another_try(tmp_path):
    from foreclosure_scraper.patch_identity import UnreachedRows
    f = tmp_path / "var" / "unreached.json"
    t0 = 1_000_000.0
    u = UnreachedRows(f)
    for i in range(3):
        assert not u.resting("k1", now=t0 + i)
        u.record("k1", finished=False, now=t0 + i)
    u.record("k2", finished=False, now=t0)
    u.save()

    u2 = UnreachedRows(f)                       # the next pass reads the file back
    assert u2.resting("k1", now=t0 + 60)        # three failed passes: set aside
    assert not u2.resting("k2", now=t0 + 60)    # one failed pass: still worked
    assert not u2.resting("k1", now=t0 + 25 * 3600)   # a day later it gets another try
    u2.record("k1", finished=False, now=t0 + 25 * 3600)     # the retry fails too
    assert u2.resting("k1", now=t0 + (25 + 30) * 3600)      # so the rest is now two days
    assert not u2.resting("k1", now=t0 + (25 + 49) * 3600)
    u2.record("k1", finished=True)
    assert not u2.resting("k1", now=t0 + 60) and "k1" not in u2.rows


def test_an_unreadable_unreached_file_is_treated_as_empty(tmp_path):
    from foreclosure_scraper.patch_identity import UnreachedRows
    f = tmp_path / "unreached.json"
    f.write_text("{not json")
    assert UnreachedRows(f).rows == {}
