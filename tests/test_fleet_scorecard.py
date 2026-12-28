"""Parsing and flag logic of scripts/fleet_scorecard.py (no network, no board)."""
import importlib.util
import os
import sqlite3
import time
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "fleet_scorecard.py"
_spec = importlib.util.spec_from_file_location("fleet_scorecard", _PATH)
fs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fs)

NOW = fs.parse_stamp("2026-01-10T12:00:00Z x")
CUTOFF = NOW - 24 * 3600


def _job(**kw):
    job = fs.parse_log([])
    job.update(name="x", live=1, silent_h=0.0, stamped=True, truncated=False)
    job.update(kw)
    return job


def test_stamps_utc_json_and_date_command():
    assert fs.parse_stamp('{"ts":"2026-01-10T12:00:00Z","kind":"job"}') == NOW
    assert fs.parse_stamp("=== 2026-01-10T12:00:00Z iter=1 ===") == NOW
    assert fs.parse_stamp("Sat Jan 10 12:00:00 EST 2026 starting") is not None
    assert fs.parse_stamp("resting until 2027-01-04T09:15:00Z") is None


def test_window_drops_old_lines_and_keeps_followers():
    lines = ["2026-01-01T00:00:00Z old", "old follower",
             "2026-01-10T11:00:00Z new", "new follower"]
    got, stamped = fs.window_lines(lines, CUTOFF, NOW)
    assert stamped and got == lines[2:]


def test_window_unknown_when_output_stopped_being_stamped():
    lines = ["2026-01-01T00:00:00Z old"] + ["work line"] * (fs.STALE_LINES + 1)
    got, stamped = fs.window_lines(lines, CUTOFF, NOW)
    assert not stamped and got
    # resting notices after an old stamp are not work
    idle = ["2026-01-01T00:00:00Z old"] + ["resting: nothing to do"] * 500
    assert fs.window_lines(idle, CUTOFF, NOW) == ([], True)


def test_parse_counts_answers_saves_and_errors():
    s = fs.parse_log([
        "tax_lien: this run {'confirmed': 3, 'checked': 5, 'unconfirmed': 2} in 9s | ledger {'confirmed': 999}",
        "2026-01-10 11:00:00 [info     ] board_db.patched   applied=16 existing=10 not_found=0",
        "2026-01-10 11:00:01 [info     ] board_db.appended  existing=10 added=4 total=14",
        "patches staged: 1,200 (dropped as dedupe_key collisions: 6,530) | applied: 0",
        "Traceback (most recent call last):",
        "reason='HTTP 429'",
    ])
    assert (s["answers"], s["checked"], s["saved"]) == (5, 5, 20)
    assert (s["staged"], s["collisions"], s["errors"], s["refusals"]) == (1200, 6530, 1, 1)


def test_repeated_passes_and_rows_are_flagged():
    lines = []
    for secs in range(6):
        lines += ["  tax_lien unconfirmed parcel:NC:x:1  [COLD]"] * 20
        lines.append("tax_lien: this run {'checked': 20, 'unconfirmed': 20} in %ds | ledger {}" % secs)
    s = fs.parse_log(lines)
    assert s["same_tail"] == 6 and s["item_keys"] == 1
    flags = fs.job_flags(_job(**{k: s[k] for k in s}), 24)
    assert sum(f.startswith("REPEATING") for f in flags) == 2


def test_zero_yield_saves_nothing_and_healthy():
    zero = fs.job_flags(_job(passes=8), 24)
    assert zero and zero[0].startswith("NEAR-ZERO")
    none_saved = fs.job_flags(_job(passes=8, answers=40, collisions=50), 24)
    assert any(f.startswith("SAVES NOTHING") for f in none_saved)
    assert fs.job_flags(_job(passes=8, saved=500, answers=40), 24) == []


def test_dead_process_flag_needs_silence_and_no_process():
    base = dict(passes=2, saved=5, silent_h=9.0)
    assert any(f.startswith("NO PROCESS") for f in fs.job_flags(_job(live=0, **base), 24))
    assert not fs.job_flags(_job(live=1, **base), 24)
    assert not fs.job_flags(_job(live=0, resting_now=True, **base), 24)


def test_process_matching():
    assert fs.process_matches("fill_SC", [], "python -u scripts/gapfill/fill.py work SC")
    assert not fs.process_matches("fill_SC", [], "python -u scripts/gapfill/fill.py work NC")
    assert fs.process_matches("meck_codeenf", [], "py scripts/backfill_mecklenburg_code_enforcement.py")
    assert fs.job_name("/r/logs/manual_deed_chain_v2_run.log") == "deed_chain_v2"
    assert fs.job_name("/r/logs/comps_sweep_20261228.log") == "comps_sweep"


def test_host_flags():
    host = dict(disk_pct=95, disk_free_gb=3.0, mem_free_gb=1.0, oom_kills=1,
                export_pending=41, export_oldest_h=1, jobs_live=0)
    words = " ".join(fs.host_flags(host))
    for word in ("LOW DISK", "LOW MEMORY", "OOM", "NOT REACHING MAC", "IDLE"):
        assert word in words


def test_reach_against_mac(tmp_path):
    db = tmp_path / "b.db"
    con = sqlite3.connect(str(db))
    con.execute("create table listings (id integer primary key, dedupe_key text, doc text, updated_at real)")
    con.execute("insert into listings values (1, 'a', '{\"raw\": {\"gapfill\": {}}}', ?)", (time.time(),))
    con.commit()
    reach = {"ledger": [["tax_lien", "a", "2026-01-10T00:00:00Z"],
                        ["tax_lien", "b", "2026-01-10T00:00:00Z"]],
             "appended": ["a"] + ["n%d" % i for i in range(150)],
             "gapfill_answered": 9, "gapfill_filled": ["z", "y"]}
    mac = {("tax_lien", "a"): "2026-01-10T00:00:00Z"}
    r = fs.check_reach(reach, mac, con)
    assert r["ledger_missing"] == {"tax_lien": 1}
    assert r["appended_missing"] == 150
    assert r["gapfill"] == (9, 2, 2, 0)
    assert len(fs.reach_flags(r)) == 2
    assert fs.recent_appends(str(db), time.time() - 60) == ["a"]


def test_hosts_file_and_wire_format(tmp_path):
    env = tmp_path / "h.env"
    env.write_text("# c\nVM1=u@h1\nVM2=\nSSH_KEY=~/k\nOTHER=1\n")
    hosts, key = fs.read_hosts(str(env))
    assert hosts == {"VM1": "u@h1"} and key == os.path.expanduser("~/k")
    assert fs.decode(("noise\n" + fs.encode({"a": 1})).encode()) == {"a": 1}
    assert "error" in fs.decode(b"", 255)
