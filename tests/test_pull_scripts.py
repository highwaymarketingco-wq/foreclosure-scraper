"""scripts/pull: lane runner, collector filter, lane files, cron lines, and what rests."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PULL = ROOT / "scripts" / "pull"
sys.path.insert(0, str(ROOT / "scripts"))

import scrape_batch  # noqa: E402
from foreclosure_scraper import rested_hosts  # noqa: E402
from foreclosure_scraper import stealth_handoff_store as store  # noqa: E402
from foreclosure_scraper.base_scraper import BaseScraper  # noqa: E402
from foreclosure_scraper.http_client import record_block_signal  # noqa: E402
from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402
from foreclosure_scraper.scrapers._registry import all_scrapers  # noqa: E402

PTS = "counties_nc.nc_ptscloud_delinquent_tax"


def _lane(name: str) -> list[str]:
    return [s for s in (PULL / "lanes" / f"{name}.txt").read_text().split() if s]


def _row(source: str) -> Listing:
    return Listing(source=source, source_url=f"https://example.invalid/{source}",
                   listing_type=ListingType.PROBATE_NOTICE, property_kind=PropertyKind.UNKNOWN,
                   state="SC", county="Union", owner_name="Sample Owner")


# ---- lane files and cron lines ------------------------------------------------------------

def test_lane_slugs_are_registered_and_appear_once():
    every = [s for n in "abcdms" for s in _lane(n)]
    assert len(every) == len(set(every)) == 227
    assert not set(every) - {s.slug for s in all_scrapers()}
    assert not [s for s in every if "sc_public_index" in s or "county_rosters" in s or "dew_lien" in s]


def test_vm3_obituary_loop_is_the_only_owner_of_its_three_sources():
    every = {s for n in "abcdms" for s in _lane(n)}
    assert not every & {f"public_notices.{s}" for s in
                        ("gannett_obituaries", "obituary_feeds", "funeral_home_rss")}


def test_realtor_backed_sources_are_rested_before_the_pull():
    seed = dict(ln.split() for ln in (PULL / "rest_seed.txt").read_text().splitlines()
                if ln and not ln.startswith("#"))
    for slug in ("national.homeharvest", "national.realtor_foreclosures", "national.distressed"):
        assert seed[slug] > "2027011623"   # past the end of the pull window


def test_cron_lines_name_scripts_that_exist():
    for f in sorted((PULL / "cron").iterdir()):
        lines = [ln for ln in f.read_text().splitlines() if ln and not ln.startswith("#")]
        assert lines
        for ln in lines:
            script = next(w for w in ln.split() if w.endswith(".sh"))
            assert (PULL / Path(script).name).is_file(), ln
            if script.endswith("/lane.sh"):
                assert "flock -n -o" in ln   # a restarted checker loop must not keep the lane lock
                assert _lane(ln.split("lane.sh ")[1].split()[0])


def test_county_probate_portals_and_nod_discovery_each_have_one_lane():
    for slug in ("sc_probate_net", "horry_probate", "greenwood_probate", "newberry_probate",
                 "greenville_probate", "sc_richland_probate"):
        assert [n for n in "abcdms" if f"counties_sc.{slug}" in _lane(n)] == ["b"]
    assert [n for n in "abcdms" if "counties.nod_discovery" in _lane(n)] == ["a"]
    by_slug = {s.slug: s for s in all_scrapers()}
    for slug in _lane("a") + _lane("b"):
        if slug.endswith(("_probate", "sc_probate_net", "nod_discovery")):
            assert not scrape_batch.skip_reason(by_slug[slug]), slug


def test_nod_discovery_does_not_query_the_refusing_register_host():
    from foreclosure_scraper.scrapers.counties_generic import nod_discovery as N
    counties = {c for _s, c, _f in N.ROD_TARGETS}
    assert not {"Burke", "Cleveland"} & counties
    assert "Lincoln" in counties


# ---- resting ------------------------------------------------------------------------------

def test_refused_obituary_hosts_rest_until_their_date():
    for host in ("thedigitalcourier.com", "www.wataugademocrat.com", "averyjournal.com",
                 "grocefuneralhome.com"):
        assert rested_hosts.is_rested(host, date(2026, 12, 30))
        assert not rested_hosts.is_rested(host, date(2027, 1, 17))
    assert not rested_hosts.is_rested("tryondailybulletin.com", date(2026, 12, 30))


def test_funeral_rss_does_not_ask_a_rested_host(monkeypatch):
    from foreclosure_scraper.scrapers.public_notices import funeral_home_rss as F
    asked: list[str] = []

    async def fake(self, host, kind):
        asked.append(host)
        return host, "", None

    monkeypatch.setattr(F.FuneralHomeRss, "_fetch_feed", fake)
    monkeypatch.setattr(F, "is_rested", lambda h: h == "grocefuneralhome.com")
    s = F.FuneralHomeRss()
    s.partial = []
    asyncio.run(s._collect())
    assert asked and "grocefuneralhome.com" not in asked


def test_burke_and_cleveland_are_not_queried():
    from foreclosure_scraper.scrapers.counties_nc import nc_rod_substitute_trustee as R
    from foreclosure_scraper.scrapers.national import cash_buyer_deeds as C
    for counties in ([c for c, *_ in R.SOURCES], [c for c, *_ in C.VENDOR_DISPATCH]):
        assert not {"Burke", "Cleveland"} & set(counties)
        assert {"Henderson", "Lincoln"} <= set(counties)


# ---- refused after some rows --------------------------------------------------------------

@pytest.mark.parametrize("code,outcome,refused", [(403, "PARTIAL", True), (503, "OK", False)])
def test_batch_marks_a_refusal_that_still_returned_rows(tmp_path, monkeypatch, code, outcome, refused):
    class Half(BaseScraper):
        slug = "test.half"
        name = "half"
        category = "test"

        async def fetch(self):
            record_block_signal(code, "example.invalid", f"HTTP {code}")
            return [_row(self.slug)]

    monkeypatch.setattr(scrape_batch, "skip_reason", lambda s: "")
    man = asyncio.run(scrape_batch.run_batch([Half()], tmp_path))
    entry = man["by_source"][0]
    assert (entry["outcome"], entry["refused"], entry["count"]) == (outcome, refused, 1)


# ---- lane.sh ------------------------------------------------------------------------------

_FAKE_PY = """#!/bin/bash
# stands in for scrape_batch.py: records the slug and writes a manifest
slug=$3; out=$5
echo "$slug" >> "$PULL_ROOT/ran"
mkdir -p "$out/stealth_leads"
r=false; [ "$slug" = "${FAKE_REFUSED:-}" ] && r=true
printf '{"by_source": [{"slug": "%s", "outcome": "OK",\\n "refused": %s}]}' "$slug" "$r" \\
  > "$out/stealth_leads/manifest.json"
"""
_FAKE_FLOCK = """#!/bin/bash
[ "$1" = -n ] && [ -f "$HOME/loop_running" ] && exit 1
exit 0
"""


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o755)


def _run_lane(tmp_path: Path, slugs: list[str], seed: str = "", rest: str = "", **env):
    code, root, live, home = (tmp_path / n for n in ("code", "pull", "live", "home"))
    for d in (root, live / "var", home, code / "scripts/pull/lanes"):
        d.mkdir(parents=True, exist_ok=True)
    (code / "scripts/pull/lanes/t.txt").write_text("\n".join(slugs) + "\n")
    (code / "scripts/pull/rest_seed.txt").write_text(seed)
    (root / "rest.txt").write_text(rest)
    _exe(code / ".venv/bin/python", _FAKE_PY)
    _exe(home / ".local/bin/flock", _FAKE_FLOCK)
    full = {**os.environ, "HOME": str(home), "PULL_ROOT": str(root), "PULL_CODE": str(code),
            "PULL_LIVE": str(live), "PULL_TIMEOUT": "env", "PTS_LOCK": str(tmp_path / "pts.lock"),
            "PULL_MIN_FREE_KB": "1", "PULL_END": "2099010100", **env}
    subprocess.run(["bash", str(PULL / "lane.sh"), "t", "2000010100"], env=full, check=True,
                   capture_output=True, text=True)
    ran = (root / "ran").read_text().split() if (root / "ran").exists() else []
    return root, live, home, ran


def test_lane_skips_rested_runs_once_and_rests_a_refusal(tmp_path):
    args = (tmp_path, ["a.one", "b.seeded", "c.expired", "d.rested", "e.refused"])
    kw = {"seed": "b.seeded 2099010100\nc.expired 2000010100\n", "rest": "d.rested\n",
          "FAKE_REFUSED": "e.refused"}
    root, _, _, ran = _run_lane(*args, **kw)
    assert ran == ["a.one", "c.expired", "e.refused"]
    assert "e.refused" in (root / "rest.txt").read_text().split()
    assert (root / "out/full/a.one/done").read_text().strip() == "0"
    (root / "ran").unlink()
    assert _run_lane(tmp_path, args[1], **{**kw, "rest": (root / "rest.txt").read_text()})[3] == []


@pytest.mark.parametrize("refused", [False, True])
def test_lane_stops_the_ptscloud_checker_and_restarts_it_unless_refused(tmp_path, refused):
    (tmp_path / "home").mkdir()
    (tmp_path / "home/loop_running").touch()
    _exe(tmp_path / "live/scripts/vm3_ptscloud_tax_verify_loop.sh", "touch restarted\n")
    _, live, _, ran = _run_lane(tmp_path, [PTS], FAKE_REFUSED=PTS if refused else "")
    assert ran == [PTS]
    for _ in range(50):
        if refused or (live / "restarted").exists():
            break
        subprocess.run(["sleep", "0.1"], check=True)
    assert (live / "var/STOP_ptscloud_verify").exists() is refused
    assert (live / "restarted").exists() is not refused


def test_lane_leaves_a_checker_someone_else_stopped(tmp_path):
    (tmp_path / "live/var").mkdir(parents=True)
    (tmp_path / "live/var/STOP_ptscloud_verify").touch()
    _, live, _, ran = _run_lane(tmp_path, [PTS])
    assert ran == [PTS] and (live / "var/STOP_ptscloud_verify").exists()


# ---- collect.sh ---------------------------------------------------------------------------

_FAKE_SSH = """#!/bin/bash
# $5 is the host, $6 the remote command; each host is a directory under $HOME/remote
case $6 in *cat\\ pull/rest.txt*) [ "$5" = "${FAIL_READ:-}" ] && exit 255;; esac
mkdir -p "$HOME/remote/$5/pull" && cd "$HOME/remote/$5" && exec bash -c "$6"
"""


@pytest.mark.parametrize("fail", ["", "h2"])
def test_collect_shares_refusals_without_erasing_any(tmp_path, fail):
    repo, home, bin_ = tmp_path / "repo", tmp_path / "home", tmp_path / "bin"
    _exe(repo / "scripts/pull/collect.sh", (PULL / "collect.sh").read_text())
    _exe(repo / ".venv/bin/python",
         '#!/bin/bash\ncase $1 in */post.py) echo "$2" >> post.calls;; *) : > "$3";; esac\n')
    _exe(bin_ / "ssh", _FAKE_SSH)
    _exe(bin_ / "scp", "#!/bin/bash\nexit 1\n")
    _exe(bin_ / "rsync", "#!/bin/bash\nexit 0\n")
    (home / ".config").mkdir(parents=True)
    (home / ".config/pull_hosts.env").write_text("VM2=h2\nVM3=h3\n")
    for host, slug in (("h2", "a.two"), ("h3", "b.three")):
        (home / "remote" / host / "pull").mkdir(parents=True)
        (home / "remote" / host / "pull/rest.txt").write_text(slug + "\n")
    env = {**os.environ, "HOME": str(home), "PATH": f"{bin_}:{os.environ['PATH']}", "FAIL_READ": fail}
    for _ in range(2):
        subprocess.run(["bash", str(repo / "scripts/pull/collect.sh")], env=env, check=True,
                       capture_output=True, text=True)
    lists = {h: (home / "remote" / h / "pull/rest.txt").read_text().split() for h in ("h2", "h3")}
    assert sorted(lists["h2"]) == (["a.two", "b.three"])      # nothing lost, nothing doubled
    assert sorted(lists["h3"]) == (["b.three"] if fail else ["a.two", "b.three"])
    # the post step runs each round, also when there was nothing new to append
    assert (repo / "post.calls").read_text().split() == ["--apply", "--apply"]


# ---- to_rows.py ---------------------------------------------------------------------------

def test_to_rows_takes_finished_batches_and_never_dew_or_court_index(tmp_path):
    base = tmp_path / "base"
    batch = base / "vm3/full/x/batch"
    sources = ["counties_sc.union_delinquent_tax", "counties_sc.sc_dew_lien_registry",
               "national.sc_public_index"]
    store.write_sharded(batch, {"generated_at": "t"},
                        {s: [_row(s).model_dump_json()] for s in sources}, remove_legacy=False)
    (batch.parent / "done").write_text("0\n")
    env = {**os.environ, "PULL_BASE": str(base), "PULL_STEALTH": str(tmp_path / "none")}
    out, used = tmp_path / "rows.json", tmp_path / "rows.dirs"
    subprocess.run([sys.executable, str(PULL / "to_rows.py"), str(out), str(used)], env=env,
                   check=True, capture_output=True, text=True)
    assert [r["source"] for r in json.loads(out.read_text())] == sources[:1]
    assert used.read_text() == str(batch.parent)


# ---- post.py --------------------------------------------------------------------------------

def _post(tmp_path, monkeypatch, *argv, ok=True):
    spec = importlib.util.spec_from_file_location("pull_post", PULL / "post.py")
    post = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(post)
    calls: list[list[str]] = []

    def run(cmd):
        calls.append(cmd)
        return ok or "refresh_existing_rows" not in cmd[1]

    monkeypatch.setattr(post, "_run", run)
    monkeypatch.setenv("PULL_BASE", str(tmp_path / "base"))
    monkeypatch.setenv("PULL_STEALTH", str(tmp_path / "none"))
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    monkeypatch.setenv("NO_BROWSER_NO_SOLVER", "1")
    return post.main(list(argv)), calls


def _batch(tmp_path, name: str, done: str = "0") -> Path:
    batch = tmp_path / "base/vm3/full" / name / "batch"
    store.write_sharded(batch, {"generated_at": "t"},
                        {name: [_row(name).model_dump_json()]}, remove_legacy=False)
    (batch.parent / "done").write_text(done + "\n")
    return batch.parent


def test_post_dry_run_marks_nothing_and_writes_nothing(tmp_path, monkeypatch):
    d = _batch(tmp_path, "x")
    rc, calls = _post(tmp_path, monkeypatch)
    assert rc == 0 and len(calls) == 3 and Path(calls[2][1]).name == "apply_sale_stage.py"
    assert not any("--apply" in c for c in calls) and "--offline" in calls[1]
    assert not (d / "refreshed").exists()


def test_post_apply_refreshes_each_finished_batch_once(tmp_path, monkeypatch):
    d, failed = _batch(tmp_path, "x"), _batch(tmp_path, "y", done="1")
    _, calls = _post(tmp_path, monkeypatch, "--apply")
    assert str(d / "batch/stealth_leads") in calls[0] and "--apply" in calls[0]
    assert str(failed / "batch/stealth_leads") not in calls[0]
    assert (d / "refreshed").exists() and not (failed / "refreshed").exists()
    _, calls = _post(tmp_path, monkeypatch, "--apply")
    assert [Path(c[1]).name for c in calls] == ["enrich_landed.py"]     # sale stage is once a day


def test_post_keeps_a_failed_refresh_for_the_next_round_and_still_enriches(tmp_path, monkeypatch):
    d = _batch(tmp_path, "x")
    rc, calls = _post(tmp_path, monkeypatch, "--apply", ok=False)
    assert rc == 1 and len(calls) == 3 and not (d / "refreshed").exists()


@pytest.mark.parametrize("switch,runs", [("post.off", 0), ("post.dry", 3)])
def test_post_switches(tmp_path, monkeypatch, switch, runs):
    _batch(tmp_path, "x")
    (tmp_path / "base" / switch).touch()
    _, calls = _post(tmp_path, monkeypatch, "--apply")
    assert len(calls) == runs and not any("--apply" in c for c in calls)


# ---- pending changes the pull relies on ---------------------------------------------------

def test_sc_dor_tax_lien_rows_survive_the_dateless_gate():
    from foreclosure_scraper.main import DATELESS_OK_SOURCES
    assert "counties_sc.sc_dor_tax_lien" in DATELESS_OK_SOURCES


def test_mac_hand_off_job_holds_the_refused_avalon_host(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    import run_stealth_sources as S
    held = {"counties_nc.nc_avalon_tax", "counties_nc.rutherford_wildfire_tax",
            "counties_nc.burke_wildfire_tax", "counties_nc.cleveland_wildfire_tax"}
    seen: list[set] = []
    monkeypatch.setattr(S, "all_scrapers", lambda: [])
    monkeypatch.setattr(S.store, "write_sharded",
                        lambda *a, **k: {"lead_count": 0, "shards": [], "shard_count": 0})
    monkeypatch.setattr(S, "PUSH", False)

    class Spy(frozenset):
        def __sub__(self, other):
            seen.append(set(other))
            return frozenset.__sub__(self, other)

    monkeypatch.setattr(S, "residential_slugs", lambda: Spy(held | {"test.other"}))
    asyncio.run(S.main())
    before = datetime.now(timezone.utc) < datetime(2027, 1, 4, 9, 15, tzinfo=timezone.utc)
    assert seen == ([held] if before else [])
