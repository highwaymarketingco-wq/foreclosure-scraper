"""scripts/backfill_jail_rosters.py (build queue J-02).

The script must (1) never write the board unless --apply, (2) reach the same
matches the pipeline would (it shares enrichment_jail_bookings.match_rosters),
(3) be polite: one request at a time, spaced, a host that pushes back is left
alone, and (4) print counts only, never a roster name.

Nothing here touches a live server or the real board: HTTP is faked and the board
is a small synthetic gzip in tmp_path. Names are obvious placeholders.
"""
from __future__ import annotations

import gzip
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import backfill_jail_rosters as bjr  # noqa: E402
from foreclosure_scraper.enrichment_jail_bookings import (  # noqa: E402
    ROSTERS,
    _norm_key,
    match_rosters,
)
from foreclosure_scraper.models import Listing  # noqa: E402


# --------------------------------------------------------------------------- #
# Fakes                                                                        #
# --------------------------------------------------------------------------- #
class _Resp:
    def __init__(self, data=None, status=200, text="", ctype="application/json"):
        self._d, self.status_code, self.text = data, status, text
        self.headers = {"content-type": ctype}

    def json(self):
        if self._d is None:
            raise ValueError("not json")
        return self._d


class _Zuercher:
    """A curl_cffi AsyncSession stand-in serving one Zuercher roster per host."""
    log: list[str] = []

    def __init__(self, hosts):
        self.hosts = hosts                       # netloc -> (status, records)

    def factory(self):
        outer = self

        class _S:
            cookies: dict = {}

            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *e):
                return False

            async def post(self, url, json=None, timeout=None, **k):
                host = url.split("/")[2]
                outer.log.append(host)
                status, records = outer.hosts[host]
                if status != 200:
                    return _Resp(None, status, "<html>forbidden</html>", "text/html")
                return _Resp({"records": records})
        return _S


def _rec(name, dob=None):
    return {"name": name, "dob": dob, "arrest_date": "2026-09-01T00:00:00.000Z",
            "hold_reasons": ["PLACEHOLDER CHARGE"]}


def _row(county, owner, state="SC", raw_extra=None, defendant=None, street_address=None):
    raw = {"owner_mailing": {"owner": owner}} if owner else {}
    raw.update(raw_extra or {})
    return {"state": state, "county": county, "raw": raw, "defendant": defendant,
            "source": "test", "source_url": "http://x", "street_address": street_address}


def _write_board(path: Path, rows: list[dict]) -> Path:
    with gzip.open(path, "wt", encoding="utf-8") as f:
        json.dump(rows, f)
    return path


# Every row below needs its OWN dedupe_key(): none has a parcel_id/case_number, so without a
# distinct street_address they'd all fall back to the SAME "url:http://x" identity (every _row()
# shares one source_url) -- confirmed live 2026-12-10, it silently collapsed 3 independent
# patches into 1 and let _patch_parts_in_place()'s own per-row match apply that one patch to
# every row sharing the key. Real leads almost always have a street_address by the time this
# script runs; these are just distinct placeholders so the fixture doesn't accidentally share
# the SAME failure mode the production UNSAFE-IDENTITY GUARD exists to catch.
LAURENS_ROWS = [
    _row("Laurens County", "TESTCASE ALPHA", street_address="100 Main St"),      # on the roster
    _row("Laurens", "TESTCASE ALPHA", street_address="101 Main St"),            # same person, bare county
    _row("Laurens County", "NOBODY HERE", street_address="102 Main St"),        # not on the roster
    _row("Laurens County", "TESTCASE ALPHA HOLDINGS LLC",
         street_address="103 Main St"),                                        # company: never eligible
    _row("Laurens County", None, defendant="PLACEHOLDER GAMMA",
         street_address="104 Main St"),                                        # defendant fallback, on roster
    _row("Laurens County", "TESTCASE ALPHA", street_address="105 Main St",
         raw_extra={"jail_booking": {"county": "Laurens"}}),                   # already flagged: skipped
    _row("Oconee County", "TESTCASE ALPHA", street_address="106 Main St"),      # other county: ignored here
    _row("Laurens County", "TESTCASE ALPHA", state="NC",
         street_address="107 Main St"),                                        # wrong state: ignored
]
LAURENS_ROSTER = [_rec("Testcase, Alpha Beta"), _rec("Placeholder, Gamma")]


# --------------------------------------------------------------------------- #
# Politeness                                                                   #
# --------------------------------------------------------------------------- #
class _Clock:
    def __init__(self):
        self.t = 100.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    async def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


@pytest.mark.asyncio
async def test_gate_spaces_requests_at_least_the_interval():
    c = _Clock()
    g = bjr.Gate(1.0, clock=c.now, sleep=c.sleep)
    for _ in range(4):
        await g.pace("h")
    assert g.requests == 4
    assert len(c.sleeps) == 3 and all(abs(s - 1.0) < 1e-9 for s in c.sleeps)


@pytest.mark.asyncio
async def test_gate_does_not_sleep_when_the_request_itself_was_slow():
    c = _Clock()
    g = bjr.Gate(1.0, clock=c.now, sleep=c.sleep)
    await g.pace("h")
    c.t += 5.0                                   # the request took 5s
    await g.pace("h")
    assert c.sleeps == []


@pytest.mark.parametrize("status", [401, 403, 429])
def test_gate_blocks_a_host_on_login_forbidden_or_rate_limit(status):
    g = bjr.Gate(0)
    g.judge("h", _Resp(None, status, "", "text/html"))
    assert g.blocked == {"h": f"HTTP {status}"}


@pytest.mark.parametrize("body", ["<html>Just a moment...</html>", "Attention Required! | Cloudflare",
                                  "<h1>Access Denied</h1>", "please verify you are human"])
def test_gate_blocks_a_host_that_serves_a_challenge_page(body):
    g = bjr.Gate(0)
    g.judge("h", _Resp(None, 200, body, "text/html"))
    assert "h" in g.blocked


def test_gate_does_not_block_on_ordinary_pages_or_json():
    g = bjr.Gate(0)
    g.judge("a", _Resp(None, 200, "<html>roster with a reCAPTCHA form widget</html>", "text/html"))
    g.judge("b", _Resp({"records": []}, 200, "captcha access denied", "application/json"))
    g.judge("c", object())                       # nothing inspectable
    assert g.blocked == {}


@pytest.mark.asyncio
async def test_a_blocked_host_refuses_further_requests():
    g = bjr.Gate(0)
    g.judge("h", _Resp(None, 403, "", "text/html"))
    with pytest.raises(bjr.HostBlocked):
        await g.pace("h")
    await g.pace("other")                        # other hosts are unaffected


@pytest.mark.asyncio
async def test_polite_session_wraps_every_adapter_session_and_restores(monkeypatch):
    import curl_cffi.requests as ccr
    srv = _Zuercher({"a.example": (200, []), "b.example": (200, [])})
    monkeypatch.setattr(ccr, "AsyncSession", srv.factory())
    original = ccr.AsyncSession
    c = _Clock()
    g = bjr.Gate(1.0, clock=c.now, sleep=c.sleep)
    with bjr.polite_curl_cffi(g):
        assert ccr.AsyncSession is not original
        async with ccr.AsyncSession(impersonate="chrome", verify=False) as s:
            assert s.cookies == {}               # attribute passthrough (XSRF echo needs it)
            await s.post("https://a.example/x", json={})
            await s.post("https://b.example/x", json={})
    assert ccr.AsyncSession is original
    assert g.requests == 2 and len(c.sleeps) == 1


@pytest.mark.asyncio
async def test_polite_session_stops_the_host_after_a_403(monkeypatch):
    import curl_cffi.requests as ccr
    srv = _Zuercher({"a.example": (403, [])})
    _Zuercher.log = []
    monkeypatch.setattr(ccr, "AsyncSession", srv.factory())
    g = bjr.Gate(0)
    with bjr.polite_curl_cffi(g):
        async with ccr.AsyncSession() as s:
            await s.post("https://a.example/x", json={})
            with pytest.raises(bjr.HostBlocked):
                await s.post("https://a.example/x", json={})
    assert _Zuercher.log == ["a.example"]        # the second request never left


def test_roster_host_matches_the_host_the_adapter_calls():
    got = {(s, c): bjr.roster_host(v, t) for s, c, v, t in ROSTERS}
    assert got[("SC", "Laurens")] == "laurens-911-sc.zuercherportal.com"
    assert got[("NC", "Transylvania")] == "cc.southernsoftware.com"
    assert got[("NC", "Cleveland")] == "p2c.clevelandcounty.com"
    assert got[("NC", "Lincoln")] == "p2c.lincolnsheriff.org"
    assert got[("NC", "Buncombe")] == "buncombecountyso.policetocitizen.com"
    assert got[("NC", "Gaston")] == "tepsweb.cityofgastonia.com"


@pytest.mark.asyncio
async def test_fetch_rosters_skips_a_host_that_already_pushed_back(monkeypatch):
    asked = []

    async def fake_load(state, county, vendor, target, dry_run=False):
        asked.append(county)
        g.blocked["cc.southernsoftware.com"] = "HTTP 403"     # first CC roster gets 403
        return (state, county), {}

    monkeypatch.setattr(bjr, "_load_roster_guarded", fake_load)
    g = bjr.Gate(0)
    entries = [e for e in ROSTERS if e[1] in ("Polk", "Transylvania")]
    out = await bjr.fetch_rosters(entries, g)
    assert asked == ["Polk"]                                   # Transylvania not asked
    assert out[("NC", "Transylvania")] == {"index": {}, "blocked": "HTTP 403"}
    assert out[("NC", "Polk")]["blocked"] == "HTTP 403"


# --------------------------------------------------------------------------- #
# Selection and the read-only scan                                             #
# --------------------------------------------------------------------------- #
def test_select_rosters_default_is_all_and_names_are_case_insensitive():
    assert bjr.select_rosters(None) == list(ROSTERS)
    assert [e[1] for e in bjr.select_rosters("cleveland, LINCOLN")] == ["Cleveland", "Lincoln"]


def test_select_rosters_rejects_an_unknown_county():
    with pytest.raises(SystemExit) as e:
        bjr.select_rosters("Cleveland,Atlantis")
    assert "atlantis" in str(e.value)


def test_scan_counts_leads_person_owned_and_skips_flagged_and_companies():
    scan = bjr.scan_board(LAURENS_ROWS, {("SC", "Laurens")})
    s = scan[("SC", "Laurens")]
    assert s["leads"] == 6                       # Oconee row and the NC row are not Laurens SC
    assert s["eligible"] == 4                    # 2 x ALPHA + NOBODY + defendant GAMMA
    assert s["keys"][_norm_key("TESTCASE", "ALPHA")] == 2


def test_would_match_equals_what_the_pipeline_rule_flags():
    """The dry-run number and the --apply result come from one rule."""
    index = {_norm_key("TESTCASE", "ALPHA"): {"dob": None},
             _norm_key("PLACEHOLDER", "GAMMA"): {"dob": None}}
    scan = bjr.scan_board(LAURENS_ROWS, {("SC", "Laurens")})
    predicted = bjr.would_match(scan[("SC", "Laurens")], index)
    listings = [Listing(source="t", source_url="http://x", state=r["state"], county=r["county"],
                        raw=dict(r["raw"]), defendant=r["defendant"]) for r in LAURENS_ROWS]
    flagged = match_rosters(listings, {("SC", "Laurens"): index})
    assert predicted == len(flagged) == 3


# --------------------------------------------------------------------------- #
# Dry run: writes nothing, prints counts only                                  #
# --------------------------------------------------------------------------- #
@pytest.fixture
def board(tmp_path):
    return _write_board(tmp_path / "listings.json.gz", LAURENS_ROWS)


@pytest.fixture
def no_board_writes(monkeypatch):
    """Any touch of the board-writer API fails the test."""
    import foreclosure_scraper.web_artifact as wa

    def boom(*a, **k):
        raise AssertionError("dry run must not touch the board writer")
    monkeypatch.setattr(wa, "board_lock", boom)
    monkeypatch.setattr(wa, "load_board", boom)
    monkeypatch.setattr(wa, "write_artifact", boom)


def _fake_zuercher(monkeypatch, hosts):
    import curl_cffi.requests as ccr
    srv = _Zuercher(hosts)
    _Zuercher.log = []
    monkeypatch.setattr(ccr, "AsyncSession", srv.factory())
    return srv


def test_dry_run_reports_counts_and_writes_nothing(monkeypatch, board, no_board_writes, capsys):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER)})
    rc = bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "SC Laurens" in out and "zuercher" in out
    assert "DRY RUN" in out
    row = next(line for line in out.splitlines() if line.startswith("SC Laurens"))
    nums = [t.replace(",", "") for t in row.split() if t.replace(",", "").isdigit()]
    assert nums == ["6", "4", "2", "3"]          # leads, person-owned, roster, would match
    assert "leads that would be flagged: 3" in out


def test_dry_run_never_prints_a_roster_name_or_charge(monkeypatch, board, no_board_writes, capsys):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER)})
    bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board)])
    cap = capsys.readouterr()
    text = (cap.out + cap.err).upper()
    for needle in ("TESTCASE", "ALPHA", "PLACEHOLDER", "GAMMA", "CHARGE"):
        assert needle not in text


def test_dry_run_does_not_fetch_a_roster_for_a_county_with_no_eligible_leads(
        monkeypatch, tmp_path, no_board_writes, capsys):
    b = _write_board(tmp_path / "b.json.gz", [_row("Oconee County", "TESTCASE ALPHA")])
    srv = _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER)})
    bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(b)])
    assert _Zuercher.log == []
    assert "no eligible leads" in capsys.readouterr().out
    assert srv is not None


def test_dry_run_reports_a_blocked_host_and_stops_asking_it(
        monkeypatch, board, no_board_writes, capsys):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (403, [])})
    rc = bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "BLOCKED (HTTP 403)" in out
    assert "hosts that pushed back: 1" in out
    assert _Zuercher.log == ["laurens-911-sc.zuercherportal.com"]      # exactly one request


def test_missing_board_file_is_a_clean_error(tmp_path, capsys):
    rc = bjr.main(["--counties", "Laurens", "--board", str(tmp_path / "nope.json.gz")])
    assert rc == 2 and "board file not found" in capsys.readouterr().err


def test_default_board_path_is_the_repo_gz_and_default_interval_is_polite():
    assert bjr.BOARD_GZ.name == "listings.json.gz" and bjr.BOARD_GZ.parent.name == "docs"
    # Lowered 1.0 -> 0.4 on 2026-12-19 after a live-tested clean run (57 real
    # requests, 14 counties / 8 vendor hosts, zero pushback); still a real
    # floor, never zero/near-zero.
    assert 0.1 <= bjr.MIN_INTERVAL <= 1.0
    # Marion SC (cms.revize.com) has a confirmed, repeated, CURRENT 429
    # history -- it must keep its own slower pace regardless of the global
    # default above.
    assert bjr._HOST_INTERVAL_OVERRIDES.get("cms.revize.com", 0) >= 1.0


# --------------------------------------------------------------------------- #
# --apply: lock -> load -> match -> write                                      #
# --------------------------------------------------------------------------- #
class _Writer:
    """Fakes wa.board_lock/reseal_board and bjr._patch_parts_in_place for the --apply tests.

    Since 2026-11-05 _amain() no longer calls wa.load_board()/wa.write_artifact() at all --
    it streams iter_board_rows(args.board) and writes via its own locally-defined
    _patch_parts_in_place(REPO / "docs", ...), which is hardcoded to the REAL repo's docs/
    regardless of --board. Left unmocked, every --apply test would patch-scan (and, if
    run_meta.json ever drifted from the live board, actually rewrite) THIS machine's real
    board. This fakes just enough to stay fully isolated: the lock and reseal are no-ops, and
    the patch step is a real, minimal patch-in-place against the test's OWN board_path (a
    single JSON-array gzip, the `board`/`_write_board` fixture's format) keyed by the SAME
    dedupe_key() the production function uses -- so a second main() call genuinely sees round
    1's own changes on disk, not a stale in-memory copy."""
    def __init__(self, board_path):
        self.board_path = board_path
        self.events: list = []
        self.patches: dict = {}
        self.last_result: dict = {}

    def install(self, monkeypatch):
        import foreclosure_scraper.web_artifact as wa
        from foreclosure_scraper.web_artifact import _APPEND_SIG_FIELDS
        outer = self

        @contextmanager
        def lock(root=None, owner="", **k):
            outer.events.append(("lock", owner))
            yield
            outer.events.append(("unlock", owner))

        def patch_parts(docs, patches, dry_run=False):
            outer.patches = patches
            with gzip.open(outer.board_path, "rt", encoding="utf-8") as f:
                rows = json.load(f)
            applied = 0
            remaining = set(patches.keys())
            for rec in rows:
                light = Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS})
                try:
                    key = light.dedupe_key()
                except Exception:
                    continue
                if key in patches:
                    remaining.discard(key)
                    raw_update = patches[key].get("raw")
                    if isinstance(raw_update, dict):
                        rec_raw = rec.get("raw")
                        if not isinstance(rec_raw, dict):
                            rec_raw = {}
                            rec["raw"] = rec_raw
                        rec_raw.update(raw_update)
                    applied += 1
            if not dry_run and applied:
                with gzip.open(outer.board_path, "wt", encoding="utf-8") as f:
                    json.dump(rows, f)
            outer.events.append(("write", len(patches), str(docs)))
            outer.last_result = {
                "applied": applied,
                "touched_parts": [("listings.json.gz", len(rows))],
                "not_found": sorted(remaining), "duplicate_key_matches": 0,
                "unsafe_identity_skipped": [],
            }
            return outer.last_result

        def reseal(docs_dir="docs", **k):
            return {}
        monkeypatch.setattr(wa, "board_lock", lock)
        monkeypatch.setattr(wa, "reseal_board", reseal)
        monkeypatch.setattr(bjr, "_patch_parts_in_place", patch_parts)
        return self


def test_apply_flags_matches_under_the_board_lock_and_writes_once(monkeypatch, board, capsys):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER)})
    w = _Writer(board).install(monkeypatch)
    rc = bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board), "--apply"])
    assert rc == 0

    kinds = [e[0] for e in w.events]
    # 2026-12-22: board_lock now wraps only the write, and reseal_board() (non-routed path)
    # takes its own separate, short lock at the very end -- see the call site's comment.
    assert kinds == ["lock", "write", "unlock", "lock", "unlock"]
    assert w.events[0][1] == "backfill_jail_rosters"
    _, n, docs = w.events[1]
    assert Path(docs).name == "docs"
    assert w.last_result["applied"] == 3

    with gzip.open(board, "rt", encoding="utf-8") as f:
        rows = json.load(f)
    flagged = [r for r in rows if (r.get("raw") or {}).get("incarceration")]
    assert len(flagged) == 3
    assert all(r["raw"]["incarceration"]["source"] == "Laurens County jail roster" for r in flagged)
    assert all(r["raw"]["jail_booking"]["confidence"] == "name_only_low" for r in flagged)
    # the company, the non-match, the other-county and other-state rows are untouched
    assert "incarceration" not in (rows[2].get("raw") or {})
    assert "incarceration" not in (rows[3].get("raw") or {})
    assert "incarceration" not in (rows[6].get("raw") or {})
    assert "incarceration" not in (rows[7].get("raw") or {})
    # the row that already carried a booking keeps exactly the one it had
    assert rows[5]["raw"]["jail_booking"] == {"county": "Laurens"}
    out = capsys.readouterr().out
    assert "flagged 3 leads" in out and "patched board" in out


def test_apply_checkpoints_per_batch_so_a_later_crash_keeps_the_earlier_write(monkeypatch, board, capsys):
    """2026-12-15: a single all-counties-at-once write at the end meant a hang or crash
    AFTER the fetch (this test simulates one in _hydrate_tyler_hits, standing in for any
    post-fetch failure -- the real-world one was the fetch itself hanging, now separately
    bounded by _load_roster_guarded) discarded every county that had already matched fine.
    Forces _CHECKPOINT_BATCH down to 1 so Laurens (processed first, ROSTERS order) and Oconee
    land in separate batches, then crashes the second batch before its own write. Laurens'
    match must already be on disk when the crash propagates -- not lost with Oconee's."""
    monkeypatch.setattr(bjr, "_CHECKPOINT_BATCH", 1)
    _fake_zuercher(monkeypatch, {
        "laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER),
        "oconee-so-sc.zuercherportal.com": (200, [_rec("Testcase, Alpha Beta")]),
    })
    w = _Writer(board).install(monkeypatch)

    calls = []

    async def hydrate_then_crash(matched):
        calls.append(len(matched))
        if len(calls) > 1:
            raise RuntimeError("simulated crash partway through the run")
        return 0
    monkeypatch.setattr(bjr, "_hydrate_tyler_hits", hydrate_then_crash)

    with pytest.raises(RuntimeError, match="simulated crash"):
        bjr.main(["--counties", "Laurens,Oconee", "--interval", "0",
                  "--board", str(board), "--apply"])

    # Laurens' batch (first) fully committed its own write before Oconee's (second) crashed.
    # 2026-12-22: board_lock now wraps only the write, not match+hydrate (see its own comment
    # at the call site), so Laurens' lock is fully released before Oconee's hydrate even
    # starts -- Oconee's crash happens with no lock held at all, hence no second lock event.
    assert len(calls) == 2
    assert [e[0] for e in w.events] == ["lock", "write", "unlock"]
    with gzip.open(board, "rt", encoding="utf-8") as f:
        rows = json.load(f)
    flagged = [r for r in rows if (r.get("raw") or {}).get("incarceration")]
    assert {r["street_address"] for r in flagged} == {"100 Main St", "101 Main St", "104 Main St"}
    # Oconee's own match (row 6, "106 Main St") never reached a write -- its batch crashed first.
    assert "incarceration" not in (rows[6].get("raw") or {})
    assert "checkpoint: counties 1-1/2" in capsys.readouterr().out


def test_apply_scans_the_board_once_per_batch_not_once_for_every_county(monkeypatch, board, capsys):
    """STREAMING_FIX_MARKER regression (2026-12-22 owner-reported 24GB OOM on the Mac): --apply
    used to build one scoped_by_county dict from a SINGLE board scan covering every usable
    county before any batch ran, holding every targeted county's Listing rows in memory for
    the whole run. The fix scans once PER CHECKPOINT BATCH instead, so at most
    _CHECKPOINT_BATCH counties' rows are ever alive at a time. With _CHECKPOINT_BATCH forced to
    1 and 2 counties selected, the board must be scanned twice (once per county's own batch),
    not once -- the only way to see this directly without a live memory profiler."""
    monkeypatch.setattr(bjr, "_CHECKPOINT_BATCH", 1)
    _fake_zuercher(monkeypatch, {
        "laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER),
        "oconee-so-sc.zuercherportal.com": (200, [_rec("Testcase, Alpha Beta")]),
    })
    _Writer(board).install(monkeypatch)

    real_iter = bjr.iter_board_rows
    calls = []

    def counting_iter(*a, **kw):
        calls.append(1)
        return real_iter(*a, **kw)
    monkeypatch.setattr(bjr, "iter_board_rows", counting_iter)

    bjr.main(["--counties", "Laurens,Oconee", "--interval", "0",
              "--board", str(board), "--apply"])

    # 1 scan for scan_board()'s own dry-run report counts + 1 per batch (2 batches here) = 3.
    # The fix is the "+1 per batch" part: before it, --apply added exactly 1 more call total
    # (one up-front scoped_by_county scan covering every county), never 1 per batch.
    # + 1 for the cross-county comparison's own streamed pass at the end (2026-12-22) = 4.
    assert len(calls) == 4
    assert "checkpoint: counties 1-1/2" in capsys.readouterr().out


def test_apply_with_no_roster_rows_never_loads_or_writes_the_board(monkeypatch, board, capsys):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, [])})
    w = _Writer(board).install(monkeypatch)
    rc = bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board), "--apply"])
    assert rc == 1 and w.events == []
    assert "nothing to apply" in capsys.readouterr().out


def test_apply_with_zero_matches_does_not_rewrite_the_board(monkeypatch, board, capsys):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com":
                                 (200, [_rec("Unrelated, Person")])})
    w = _Writer(board).install(monkeypatch)
    rc = bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board), "--apply"])
    assert rc == 0
    # 2026-12-22: board_lock now wraps only the write (see its call site's comment), and this
    # batch never produces a patch, so the lock is never acquired at all -- no point taking a
    # shared write lock for a run that has nothing to write.
    assert w.events == []
    assert "board not rewritten" in capsys.readouterr().out


def test_apply_a_second_time_flags_nothing_new(monkeypatch, board):
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER)})
    _Writer(board).install(monkeypatch)
    bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board), "--apply"])
    with gzip.open(board, "rt", encoding="utf-8") as f:
        snapshot = json.load(f)
    w2 = _Writer(board).install(monkeypatch)
    bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board), "--apply"])
    with gzip.open(board, "rt", encoding="utf-8") as f:
        rows_after = json.load(f)
    assert rows_after == snapshot
    assert w2.events == []  # nothing to patch the second time -- the lock is never taken


# --------------------------------------------------------------------------- #
# 2026-10-05: middle-name gate + re-evaluation flow through the shared rule    #
# --------------------------------------------------------------------------- #
def test_would_match_and_match_rosters_both_refuse_a_middle_name_conflict():
    rows = [_row("Laurens County", "TESTCASE ALPHA B"),      # middle B vs roster CARL
            _row("Laurens County", "PLACEHOLDER GAMMA D")]   # roster has no middle
    index = {_norm_key("TESTCASE", "ALPHA"): {"last": "TESTCASE", "first": "ALPHA", "middle": "CARL"},
             _norm_key("PLACEHOLDER", "GAMMA"): {"last": "PLACEHOLDER", "first": "GAMMA"}}
    scan = bjr.scan_board(rows, {("SC", "Laurens")})
    predicted = bjr.would_match(scan[("SC", "Laurens")], index)
    listings = [Listing(source="t", source_url="http://x", state=r["state"], county=r["county"],
                        raw=dict(r["raw"]), defendant=r["defendant"]) for r in rows]
    flagged = match_rosters(listings, {("SC", "Laurens"): index})
    assert predicted == len(flagged) == 1
    assert "jail_booking" not in listings[0].raw


def test_dry_run_does_not_commit_the_roster_sidecar(monkeypatch, board, no_board_writes, capsys):
    from foreclosure_scraper import jail_roster_history as jrh
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com": (200, LAURENS_ROSTER)})
    bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(board)])
    out = capsys.readouterr().out
    assert "already-flagged leads re-checked: 0" in out
    con = jrh.connect()
    try:
        assert jrh.recent_roster_sizes(con, "SC", "Laurens") == []
        assert con.execute("SELECT COUNT(*) FROM bookings").fetchone()[0] == 0
    finally:
        con.close()


def test_apply_writes_when_only_an_existing_conflict_was_cleared(monkeypatch, tmp_path, capsys):
    stamp = {"county": "Laurens", "state": "SC", "matched_name": "ALPHA TESTCASE",
             "confidence": "name_only_low", "release_status": "in_custody"}
    rows = [_row("Laurens County", "TESTCASE ALPHA Q",
                 raw_extra={"jail_booking": stamp,
                            "incarceration": {"source": "Laurens County jail roster"}})]
    b = _write_board(tmp_path / "b.json.gz", rows)
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com":
                                 (200, [_rec("Testcase, Alpha Beta")])})
    w = _Writer(b).install(monkeypatch)
    rc = bjr.main(["--counties", "Laurens", "--interval", "0", "--board", str(b), "--apply"])
    assert rc == 0
    # 2026-12-22: + reseal_board()'s own separate lock at the end (non-routed path).
    assert [e[0] for e in w.events] == ["lock", "write", "unlock", "lock", "unlock"]
    out = capsys.readouterr().out
    assert "cleared 1" in out
    # the clear must actually land on disk: _raw_patch() (2026-12-10) carries each key
    # match_rosters() popped forward as an explicit None, since a merge-only patch can
    # never express "delete this key" by simply omitting it (see _raw_patch()'s docstring
    # comment in backfill_jail_rosters.py) -- confirmed live this was silently NOT clearing
    # before that fix. The merge (same as web_artifact.patch_existing_rows()) leaves the key
    # present with a null value rather than removing it -- falsy either way to every reader.
    with gzip.open(b, "rt", encoding="utf-8") as f:
        rows_after = json.load(f)
    assert not (rows_after[0].get("raw") or {}).get("jail_booking")
    assert not (rows_after[0].get("raw") or {}).get("incarceration")
    assert "TESTCASE" not in out.upper() and "ALPHA" not in out.upper()


# --------------------------------------------------------------------------- #
# --apply on a BOARD_DB-routed docs/                                           #
# --------------------------------------------------------------------------- #
def test_apply_on_the_board_database_patches_it_and_clears_keys(monkeypatch, tmp_path, capsys):
    """2026-12-21 (VM3): with BOARD_DB set the script rewrote docs/ parts itself and then died
    in reseal_board() with NotRoutedYet. It must write through the database, and a cleared
    stamp must still be cleared there (explicit None)."""
    from foreclosure_scraper import board_db
    from foreclosure_scraper import web_artifact as wa

    def lead(i, owner, **raw):
        return Listing(source="test", source_url=f"http://x/{i}", state="SC", county="Laurens",
                       street_address=f"{100 + i} Main St",
                       raw={"owner_mailing": {"owner": owner}, **raw})

    stamp = {"county": "Laurens", "state": "SC", "matched_name": "ALPHA TESTCASE",
             "confidence": "name_only_low", "release_status": "in_custody"}
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    board_db._SEEN_SEQ.clear()
    wa._LOAD_STAMPS.clear()
    docs = tmp_path / "docs"
    docs.mkdir()
    wa.write_artifact([lead(0, "TESTCASE ALPHA"),
                       lead(1, "TESTCASE ALPHA Q", jail_booking=stamp,
                            incarceration={"source": "Laurens County jail roster"})],
                      {"notes": "seed"}, docs_dir=docs)
    db = tmp_path / "board.db"
    monkeypatch.setenv(board_db.ENV, str(db))
    board_db.import_from_docs(docs, db)
    monkeypatch.setattr(bjr, "REPO", tmp_path)
    _fake_zuercher(monkeypatch, {"laurens-911-sc.zuercherportal.com":
                                 (200, [_rec("Testcase, Alpha Beta")])})
    files = {p.name: p.read_bytes() for p in docs.iterdir() if p.is_file()}
    try:
        rc = bjr.main(["--counties", "Laurens", "--interval", "0",
                       "--board", str(docs / "listings.json.gz"), "--apply"])
        rows = list(board_db.iter_records())
    finally:
        board_db._BOUND_CACHE.clear()
        board_db._SEEN_SEQ.clear()

    assert rc == 0
    assert rows[0]["raw"]["jail_booking"]["confidence"] == "name_only_low"
    assert rows[1]["raw"]["jail_booking"] is None and rows[1]["raw"]["incarceration"] is None
    assert rows[1]["raw"]["owner_mailing"] == {"owner": "TESTCASE ALPHA Q"}
    # docs/ is the export's to write: untouched
    assert {p.name: p.read_bytes() for p in docs.iterdir() if p.is_file()} == files
    assert "rows updated across the board database" in capsys.readouterr().out


def test_lookup_rows_leaves_out_permit_rows_with_an_unconfirmed_owner(tmp_path, monkeypatch):
    """2026-12-23: the shared person-lookup rule, not a copy. All three board reads of this
    script go through lookup_rows()."""
    from foreclosure_scraper import patch_identity
    assert bjr.owner_unconfirmed_for_person_lookup is patch_identity.owner_unconfirmed_for_person_lookup
    permit = "counties_nc.nc_metro_demolition_permits"
    rows = [{"id": 1, "source": permit, "state": "NC", "raw": {}},
            {"id": 2, "source": "counties_nc.rutherford_tax", "state": "NC", "raw": {}},
            {"id": 3, "source": permit, "state": "NC",
             "raw": {"parcel_record_owner": {"name": "SAINE JAMES"}}}]
    monkeypatch.setattr(bjr, "iter_board_rows", lambda board: iter(rows))
    assert [r["id"] for r in bjr.lookup_rows("x")] == [2, 3]
    src = Path(bjr.__file__).read_text()
    assert "iter_board_rows(args.board)" not in src and src.count("lookup_rows(args.board)") == 3
