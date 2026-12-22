"""Read records: a county is credited only on dated proof that its source was read."""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from foreclosure_scraper import read_records as RR

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "gap_matrix.py"
_SPEC = importlib.util.spec_from_file_location("gap_matrix_rr", _PATH)
gm = importlib.util.module_from_spec(_SPEC)
sys.modules["gap_matrix_rr"] = gm
_SPEC.loader.exec_module(gm)

AT = datetime(2026, 12, 20, 3, 0, 0, tzinfo=timezone.utc)
LANE = {"type": "lane_pass", "lane": "backfill_jail_rosters"}


def rec(**kw):
    base = dict(columns=["jail_booking"], state="NC", county="Lee", source="roster",
                rows_compared=3420, evidence=LANE, read_at=AT, valid_days=7)
    base.update(kw)
    return RR.make(**base)


def test_a_lane_pass_record_is_accepted_and_round_trips(tmp_path):
    f = tmp_path / "vm3.jsonl"
    assert RR.append(f, [rec()]) == 1
    got, bad = RR.load(tmp_path)
    assert bad == [] and got[0]["county"] == "Lee" and got[0]["read_at"] == "2026-12-20T03:00:00Z"


@pytest.mark.parametrize("kw, why", [
    (dict(columns=["jail_booking_new"]), "columns"),          # a roster read does not settle it
    (dict(columns=["comps"]), "columns"),
    (dict(county="Atlantis"), "county"),
    (dict(source=""), "source"),
    (dict(rows_compared=None), "rows were compared"),         # a lane must say what it compared
    (dict(evidence={"type": "lane_exists"}), "evidence.type"),
    (dict(evidence={"type": "lane_pass"}), "names its lane"),
    (dict(evidence={"type": "log"}, rows_compared=None), "cites the file"),
    (dict(valid_days=0), "valid_days"),
])
def test_records_without_proof_are_refused(kw, why):
    with pytest.raises(ValueError, match=why):
        rec(**kw)


def test_a_backfilled_record_must_cite_its_log_and_may_lack_a_row_count():
    r = rec(evidence={"type": "log", "ref": "VM3 logs/backfill_jail_rosters_continuous.log 2026-12-20 03:00"},
            rows_compared=None)
    assert RR.valid(r) is None


def test_a_bad_line_credits_nothing_and_is_reported(tmp_path):
    good = rec()
    (tmp_path / "a.jsonl").write_text(json.dumps(good) + "\nnot json\n"
                                      + json.dumps({**good, "evidence": {"type": "trust me"}}) + "\n")
    got, bad = RR.load(tmp_path)
    assert len(got) == 1 and len(bad) == 2
    with pytest.raises(ValueError):
        RR.append(tmp_path / "b.jsonl", [good, {**good, "county": "Nowhere"}])
    assert not (tmp_path / "b.jsonl").exists()            # one bad record: nothing written


def test_a_record_covers_only_its_period():
    r = rec()
    assert ("jail_booking", "NC", "Lee") in RR.index([r], date(2026, 12, 20))
    assert ("jail_booking", "NC", "Lee") in RR.index([r], date(2026, 12, 27))
    assert RR.index([r], date(2026, 12, 28)) == {}        # eight days later: expired
    assert RR.index([r], date(2026, 12, 19)) == {}        # never before the read
    newer = rec(read_at=datetime(2026, 12, 22, 3, 0, 0, tzinfo=timezone.utc), rows_compared=3500)
    assert RR.index([r, newer], date(2026, 12, 23))[("jail_booking", "NC", "Lee")]["rows_compared"] == 3500


def _cube():
    cube = gm.Cube(today=date(2026, 12, 22))
    for i in range(6):
        cube.add({"source": "s", "source_url": f"https://x/{i}", "listing_type": "tax_lien",
                  "property_kind": "single_family", "state": "NC", "county": "Lee",
                  "parcel_id": f"10{i}", "owner_name": f"DOE JOHN{i}", "raw": {}})
    return cube


def test_matrix_credits_a_county_with_a_read_record_and_not_without():
    cube = _cube()
    plain = gm.roll_up(cube, {}, {})
    c0 = plain["cells"][("NC", "Lee", "jail_booking")]
    assert c0["app"] == 6 and c0["target"] == 0
    reads = RR.index([rec()], date(2026, 12, 22))
    c1 = gm.roll_up(cube, {}, {}, None, reads)["cells"][("NC", "Lee", "jail_booking")]
    assert c1["target"] == 6 and c1["read_record"]["evidence"]["type"] == "lane_pass"
    # the same read says nothing about the cross-county column
    assert gm.roll_up(cube, {}, {}, None, reads)["cells"][("NC", "Lee", "jail_booking_new")]["target"] == 0
    # an expired record credits nothing
    old = RR.index([rec()], date(2027, 1, 15))
    assert gm.roll_up(cube, {}, {}, None, old)["cells"][("NC", "Lee", "jail_booking")]["target"] == 0


def test_tax_columns_take_a_roll_record():
    cube = _cube()
    r = rec(columns=["multi_year_delinquent_tax", "two_year_delinquent", "tax_aging_surfaced"],
            source="county delinquent roll", evidence={"type": "roll_file", "ref": "data/rolls/lee_2026-12-20.csv"},
            rows_compared=None, valid_days=45)
    cells = gm.roll_up(cube, {}, {}, None, RR.index([r], date(2026, 12, 22)))["cells"]
    for col in ("multi_year_delinquent_tax", "two_year_delinquent", "tax_aging_surfaced"):
        assert cells[("NC", "Lee", col)]["target"] == cells[("NC", "Lee", col)]["app"] > 0


def test_assessed_value_answered_negative_is_checked():
    base = {"source": "s", "source_url": "https://x/1", "listing_type": "tax_lien", "state": "NC",
            "county": "Lee", "parcel_id": "101"}
    matched_no_value = {**base, "raw": {"gis": {"queried": True}, "gis_attrs": {"matched": True, "market_value": None}}}
    no_parcel_found = {**base, "raw": {"gis": {"queried": True}, "gis_attrs": {"matched": False}}}
    never_queried = {**base, "raw": {}}
    assert "assessed_value" in gm.checked_columns(matched_no_value, set(), {})
    assert "assessed_value" not in gm.checked_columns(no_parcel_found, set(), {})
    assert "assessed_value" not in gm.checked_columns(never_queried, set(), {})
    cube = gm.Cube(today=date(2026, 12, 22))
    for r in (matched_no_value, no_parcel_found, never_queried):
        cube.add(json.loads(json.dumps(r)))
    c = gm.roll_up(cube, {}, {})["cells"][("NC", "Lee", "assessed_value")]
    assert c["app"] == 3 and c["target"] == 1


def test_replace_latest_keeps_one_record_per_county(tmp_path):
    f = tmp_path / "jail_rosters.jsonl"
    assert RR.replace_latest(f, [rec(), rec(county="Guilford", rows_compared=16805)]) == 2
    newer = rec(read_at=datetime(2026, 12, 21, 3, 0, 0, tzinfo=timezone.utc), rows_compared=3421)
    assert RR.replace_latest(f, [newer]) == 2
    got, bad = RR.load(tmp_path)
    assert bad == [] and {(r["county"], r["rows_compared"]) for r in got} == {("Lee", 3421), ("Guilford", 16805)}


def _jail_script():
    spec = importlib.util.spec_from_file_location(
        "backfill_jail_rosters_rr", Path(__file__).resolve().parents[1] / "scripts" / "backfill_jail_rosters.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Roster(dict):
    def __init__(self, n, healthy):
        super().__init__({("DOE", f"J{i}"): {} for i in range(n)})
        self.healthy = healthy


class _Li:
    def __init__(self, state, county):
        self.state, self.county = state, county


def test_jail_lane_writes_a_record_only_for_a_healthy_roster():
    mod = _jail_script()
    usable = {("NC", "Lee"): _Roster(131, True), ("NC", "Guilford"): _Roster(40, False)}
    scoped = [_Li("NC", "Lee")] * 5 + [_Li("NC", "Guilford County")] * 7
    got = mod.roster_read_records(list(usable), usable, {("NC", "Lee"): "dcn"}, scoped, now=AT)
    assert [(r["county"], r["rows_compared"], r["source_rows"]) for r in got] == [("Lee", 5, 131)]
    assert got[0]["columns"] == ["jail_booking"] and got[0]["evidence"]["lane"] == "backfill_jail_rosters"
    assert RR.valid(got[0]) is None
