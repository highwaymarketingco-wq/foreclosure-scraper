import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import snapshot_tax_rolls as S  # noqa: E402
from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402


def test_which_sources_are_rolls():
    assert S.is_roll("counties_sc.qpaybill_delinquent_roll") and S.is_roll("counties_sc.york_overage_claims")
    assert not S.is_roll("counties_sc.sc_probate_net") and not S.is_roll("counties_nc.nc_county_tax_foreclosure")


def test_snapshot_is_dated_and_never_overwritten(tmp_path):
    d = tmp_path / "pull" / "vm2" / "full" / "counties_nc.rowan_delinquent_tax"
    store.write_sharded(d / "batch", {"generated_at": "2026-12-30T10:00:00Z", "by_source": []},
                        {"counties_nc.rowan_delinquent_tax": [json.dumps({"parcel_id": "1"})]})
    (d / "done").write_text("0\n")
    base, dest = tmp_path / "pull", tmp_path / "snap"
    assert S.snapshot(base, dest, apply=False)["would write"] == 1 and not dest.exists()
    assert S.snapshot(base, dest, apply=True)["written"] == 1
    out = dest / "2026" / "2026-12-30" / "counties_nc.rowan_delinquent_tax__vm2.jsonl.gz"
    assert json.loads(gzip.open(out, "rt").readline()) == {"parcel_id": "1"}
    assert S.snapshot(base, dest, apply=True) == {"written": 0, "would write": 0, "already held": 1,
                                                  "empty": 0, "damaged": 0}


def test_nightly_backup_sends_only_new_snapshot_files(tmp_path):
    import nightly_board_backup as B

    (tmp_path / "2026" / "d").mkdir(parents=True)
    (tmp_path / "2026" / "d" / "a.jsonl.gz").write_bytes(b"x")
    (tmp_path / "2026" / "d" / "a.meta.json").write_text("{}")
    sent = []

    class T:
        def ssh(self, cmd, **kw):
            return "roll_snapshots/2026/d/a.meta.json\n"

        def upload(self, path, name, digest):
            sent.append(name)

    assert B.copy_roll_snapshots(T(), tmp_path) == 1 and sent == ["roll_snapshots/2026/d/a.jsonl.gz"]
