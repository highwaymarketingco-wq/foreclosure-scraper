"""vacant_lot_parcel_layers.py: one shared verifier over the three standalone vacant-parcel
scrapers (transylvania_vacant, spartanburg_vacant, gaston_vacant), each re-queried live against
the SAME public ArcGIS layer the scraper itself reads -- two different transports by layer size
(see the module's own docstring for the live-counted row totals that drove the split):
spartanburg_vacant (5,014 total features, its own already-filtered "allvacant" layer) loads
whole once per sweep run via `_arcgis_layer.layer_for()`; transylvania_vacant (31,837) and
gaston_vacant (118,259), both on a shared countywide parcel service, use a targeted per-row
`_arcgis_layer.query_one()` instead.

Uses a synthetic fake ArcGIS client (meta/count/page/query_one JSON shapes, no real fixture
bytes) rather than a captured-response bundle: `_arcgis_layer.py`'s own request/response
contract is already covered by code_enforcement_adl.py's real-fixture test; what this file pins
is THIS module's own logic (per-source transport choice, per-source key fields, per-source
vacancy test, applies() scoping, verdict mapping).
"""
from __future__ import annotations

import asyncio

import pytest

from foreclosure_scraper.verification.verifiers import _arcgis_layer as agl
from foreclosure_scraper.verification.verifiers import vacant_lot_parcel_layers as V


@pytest.fixture(autouse=True)
def _no_run_cache():
    agl._RUNS.clear()


def run(coro):
    return asyncio.run(coro)


class _FakeClient:
    """Dispatches by URL shape, the same four shapes _arcgis_layer.py itself builds:
    meta (bare `{layer}?f=json`, no "/query"), count (`returnCountOnly=true`), a paged whole-
    layer load (`resultOffset`), or a one-shot query_one (`/query?...` with neither)."""

    def __init__(self, features: list[dict], *, count: int | None = None, fail: bool = False):
        self.features = features
        self.count = count if count is not None else len(features)
        self.fail = fail

    async def get_json(self, url: str):
        if self.fail:
            raise RuntimeError("boom")
        if "/query" not in url:
            return {"editingInfo": {"dataLastEditDate": 1700000000000}}
        if "returnCountOnly=true" in url:
            return {"count": self.count}
        return {"features": [{"attributes": a} for a in self.features]}


def _row(source: str, parcel_id: str, state: str, county: str):
    return {"source": source, "parcel_id": parcel_id, "state": state, "county": county}


def test_applies_scoped_to_the_three_sources_with_a_parcel_id():
    row = _row("counties_nc.transylvania_vacant", "T12345", "NC", "Transylvania")
    assert V.applies(row)
    assert not V.applies(dict(row, parcel_id=""))
    assert not V.applies(dict(row, state="SC"))
    assert not V.applies(dict(row, county="Henderson"))
    assert not V.applies(_row("counties_nc.other_source", "T12345", "NC", "Transylvania"))


def test_transylvania_confirmed_still_vacant_via_query_one(monkeypatch):
    client = _FakeClient([{"PIN": "T12345", "BUILDING_V": 0}])
    res = run(V.verify(_row("counties_nc.transylvania_vacant", "T12345", "NC", "Transylvania"),
                       client))
    assert res.verdict == "confirmed"


def test_transylvania_stale_once_building_value_is_nonzero(monkeypatch):
    client = _FakeClient([{"PIN": "T12345", "BUILDING_V": 45000}])
    res = run(V.verify(_row("counties_nc.transylvania_vacant", "T12345", "NC", "Transylvania"),
                       client))
    assert res.verdict == "stale" and res.evidence["reason"] == "no_longer_vacant"


def test_transylvania_refuted_when_query_one_comes_back_empty(monkeypatch):
    client = _FakeClient([])
    res = run(V.verify(_row("counties_nc.transylvania_vacant", "T12345", "NC", "Transylvania"),
                       client))
    assert res.verdict == "refuted" and res.evidence["reason"] == "not_on_layer"


def test_transylvania_query_failure_is_unconfirmed_never_refuted(monkeypatch):
    client = _FakeClient([], fail=True)
    res = run(V.verify(_row("counties_nc.transylvania_vacant", "T12345", "NC", "Transylvania"),
                       client))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "query_failed"


def test_spartanburg_presence_alone_is_confirmed_via_whole_layer_load(monkeypatch):
    client = _FakeClient([{"TAXPIN": "SP999"}])
    res = run(V.verify(_row("counties_sc.spartanburg_vacant", "SP999", "SC", "Spartanburg"),
                       client))
    assert res.verdict == "confirmed"


def test_spartanburg_refuted_once_dropped_from_the_filtered_layer(monkeypatch):
    client = _FakeClient([{"TAXPIN": "OTHER111"}])
    res = run(V.verify(_row("counties_sc.spartanburg_vacant", "SP999", "SC", "Spartanburg"),
                       client))
    assert res.verdict == "refuted" and res.evidence["reason"] == "not_on_layer"


def test_spartanburg_incomplete_layer_load_is_unconfirmed(monkeypatch):
    client = _FakeClient([{"TAXPIN": "SP999"}], count=5000)  # count says 5000, only 1 loaded
    res = run(V.verify(_row("counties_sc.spartanburg_vacant", "SP999", "SC", "Spartanburg"),
                       client))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "layer_incomplete"


def test_spartanburg_layer_fetch_failure_is_unconfirmed(monkeypatch):
    client = _FakeClient([], fail=True)
    res = run(V.verify(_row("counties_sc.spartanburg_vacant", "SP999", "SC", "Spartanburg"),
                       client))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "layer_unavailable"


def test_gaston_matches_on_pin_or_pid_and_reads_vacantimpro(monkeypatch):
    client = _FakeClient([{"PIN": "", "PID": "G777", "VacantImpro": "Vacant"}])
    res = run(V.verify(_row("counties_nc.gaston_vacant", "G777", "NC", "Gaston"), client))
    assert res.verdict == "confirmed"


def test_gaston_stale_once_vacantimpro_flips(monkeypatch):
    client = _FakeClient([{"PIN": "G777", "PID": "", "VacantImpro": "Improved"}])
    res = run(V.verify(_row("counties_nc.gaston_vacant", "G777", "NC", "Gaston"), client))
    assert res.verdict == "stale"


def test_no_parcel_id_is_unconfirmed_without_a_fetch():
    class _Unreachable:
        async def get_json(self, url):
            raise AssertionError("must not fetch with no parcel id")
    res = run(V.verify(_row("counties_nc.transylvania_vacant", "", "NC", "Transylvania"),
                       _Unreachable()))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "no_identity"


def test_one_layer_load_shared_across_rows_from_the_same_whole_layer_source(monkeypatch):
    calls = {"count": 0}

    class _CountingClient(_FakeClient):
        async def get_json(self, url):
            calls["count"] += 1
            return await super().get_json(url)

    client = _CountingClient([{"TAXPIN": "SP1"}, {"TAXPIN": "SP2"}])

    async def _run_all():
        rows = [_row("counties_sc.spartanburg_vacant", "SP1", "SC", "Spartanburg"),
                _row("counties_sc.spartanburg_vacant", "SP2", "SC", "Spartanburg")]
        return await asyncio.gather(*(V.verify(r, client) for r in rows))

    results = run(_run_all())
    assert [r.verdict for r in results] == ["confirmed", "confirmed"]
    # meta + count + one page = 3 requests total, however many rows asked about this layer
    assert calls["count"] == 3


def test_query_one_fires_once_per_row_not_cached(monkeypatch):
    """Unlike the whole-layer path, query_one has no per-run cache -- each row of a
    too-big-to-load-whole source asks its own targeted question."""
    calls = {"count": 0}

    class _CountingClient(_FakeClient):
        async def get_json(self, url):
            calls["count"] += 1
            return await super().get_json(url)

    client = _CountingClient([{"PIN": "T1", "BUILDING_V": 0}])

    async def _run_all():
        rows = [_row("counties_nc.transylvania_vacant", "T1", "NC", "Transylvania"),
                _row("counties_nc.transylvania_vacant", "T1", "NC", "Transylvania")]
        return await asyncio.gather(*(V.verify(r, client) for r in rows))

    results = run(_run_all())
    assert [r.verdict for r in results] == ["confirmed", "confirmed"]
    assert calls["count"] == 2


# ---------------------------------------------------------------------------
# prefetch(): many parcels in one IN (...) request, the same answers as one query per parcel
# ---------------------------------------------------------------------------
import json  # noqa: E402

from foreclosure_scraper.verification.fetch import ReplayFetcher  # noqa: E402

TRANS = "counties_nc.transylvania_vacant"
GAST = "counties_nc.gaston_vacant"


@pytest.fixture(autouse=True)
def _empty_batch_cache():
    V._CACHE.clear()
    yield
    V._CACHE.clear()


def _single_url(src, pin):
    where = " OR ".join(f"{kf}='{pin}'" for kf in src.key_fields)
    return agl.query_url(src.layer, {"where": where, "outFields": ",".join(src.out_fields),
                                     "returnGeometry": "false", "resultRecordCount": "2000"})


def _reply(*attrs, **extra):
    return json.dumps({"features": [{"attributes": a} for a in attrs], **extra})


def _both_ways(source, rows, world, batch_replies):
    src = V._SOURCES[source]
    singles = {_single_url(src, r["parcel_id"]):
               _reply(*[a for a in world if r["parcel_id"] in [a.get(k) for k in src.key_fields]])
               for r in rows}

    async def old():
        f = ReplayFetcher(singles)
        return [await V.verify(r, f) for r in rows]

    async def new():
        f = ReplayFetcher({**singles, **batch_replies})
        await V.prefetch(rows, f)
        n = len(f.asked)
        return [await V.verify(r, f) for r in rows], f, n

    a = run(old())
    V._CACHE.clear()
    b, f, n = run(new())
    return [(x.verdict, x.evidence) for x in a], [(x.verdict, x.evidence) for x in b], f, n


def _sans_batched(ev):
    return {k: v for k, v in ev.items() if k != "batched"}


def test_prefetch_gives_the_single_query_answer_for_confirmed_stale_and_refuted_rows():
    src = V._SOURCES[TRANS]
    rows = [_row(TRANS, p, "NC", "Transylvania") for p in ("T1", "T2", "T3", "T4", "T1")]
    world = [{"PIN": "T1", "BUILDING_V": 0}, {"PIN": "T2", "BUILDING_V": 45000},
             {"PIN": "T4", "BUILDING_V": 0}, {"PIN": "T4", "BUILDING_V": 0}]     # T3 absent; T4 twice
    batch = {V.batch_url(src, ["T1", "T2", "T3", "T4"]): _reply(*world)}
    old, new, f, n = _both_ways(TRANS, rows, world, batch)
    assert [v for v, _ in old] == ["confirmed", "stale", "refuted", "confirmed", "confirmed"]
    assert [(v, _sans_batched(e)) for v, e in new] == old
    assert all(e.get("batched") is True for _, e in new)
    assert n == 1 and len(f.asked) == 1 and len(V._CACHE) == 0     # one request for five rows


def test_prefetch_matches_gaston_rows_on_either_key_field():
    src = V._SOURCES[GAST]
    rows = [_row(GAST, p, "NC", "Gaston") for p in ("G1", "G2", "G3")]
    world = [{"PIN": "G1", "PID": "999", "VacantImpro": "Vacant"},
             {"PIN": "", "PID": "G2", "VacantImpro": "Improved"}]
    old, new, f, n = _both_ways(GAST, rows, world, {V.batch_url(src, ["G1", "G2", "G3"]): _reply(*world)})
    assert [v for v, _ in old] == ["confirmed", "stale", "refuted"]
    assert [(v, _sans_batched(e)) for v, e in new] == old and len(f.asked) == 1


@pytest.mark.parametrize("extra", [{"exceededTransferLimit": True}, {"error": {"code": 400}}])
def test_a_truncated_or_error_reply_is_never_read_as_not_on_layer(extra):
    """The cut reply lists T1 only: read as whole, T2 would be `refuted` (not_on_layer)."""
    src = V._SOURCES[TRANS]
    rows = [_row(TRANS, p, "NC", "Transylvania") for p in ("T1", "T2")]
    world = [{"PIN": "T1", "BUILDING_V": 0}, {"PIN": "T2", "BUILDING_V": 0}]
    old, new, f, n = _both_ways(TRANS, rows, world, {V.batch_url(src, ["T1", "T2"]): _reply(world[0], **extra)})
    assert [v for v, _ in old] == ["confirmed", "confirmed"]
    assert new == old and n == 1 and len(f.asked) == 3 and len(V._CACHE) == 0


def test_a_feature_that_is_not_exactly_a_queried_id_files_nothing():
    src = V._SOURCES[GAST]
    rows = [_row(GAST, p, "NC", "Gaston") for p in ("g1", "G2")]
    for a in ({"PIN": "G1", "PID": "", "VacantImpro": "Vacant"},            # case-insensitive match
              {"PIN": "G2", "PID": "g1 ", "VacantImpro": "Vacant"},         # exact on one field, padded on the other
              {"PIN": "X", "PID": "Y", "VacantImpro": "Vacant"},            # not asked for
              {"PIN": 2.0, "PID": "G2", "VacantImpro": "Vacant"}):
        V._CACHE.clear()
        run(V.prefetch(rows, ReplayFetcher({V.batch_url(src, ["g1", "G2"]): _reply(a)})))
        assert len(V._CACHE) == 0, a


def test_a_parcel_id_whose_features_disagree_is_left_to_the_single_query():
    src = V._SOURCES[TRANS]
    rows = [_row(TRANS, p, "NC", "Transylvania") for p in ("T1", "T2")]
    reply = _reply({"PIN": "T1", "BUILDING_V": 0}, {"PIN": "T1", "BUILDING_V": 9}, {"PIN": "T2", "BUILDING_V": 0})
    run(V.prefetch(rows, ReplayFetcher({V.batch_url(src, ["T1", "T2"]): reply})))
    assert V._CACHE.take(V._cache_key(src, "T1")) is None
    assert V._CACHE.take(V._cache_key(src, "T2")) == [{"PIN": "T2", "BUILDING_V": 0}]


def test_prefetch_skips_the_whole_layer_source_and_unbatchable_ids_and_never_raises():
    rows = [_row("counties_sc.spartanburg_vacant", "SP1", "SC", "Spartanburg"),
            _row(TRANS, "O'NEIL", "NC", "Transylvania"), _row(TRANS, "", "NC", "Transylvania"),
            _row("counties_nc.other", "X", "NC", "Wake")]
    f = ReplayFetcher({})
    run(V.prefetch(rows, f))
    assert f.asked == [] and len(V._CACHE) == 0
    src = V._SOURCES[TRANS]
    row = _row(TRANS, "T1", "NC", "Transylvania")
    single = {_single_url(src, "T1"): _reply({"PIN": "T1", "BUILDING_V": 0})}
    for bad in (RuntimeError("HTTP 500"), "<html>", "[]", '{"features": null}', None):
        V._CACHE.clear()
        f = ReplayFetcher(single if bad is None else {**single, V.batch_url(src, ["T1"]): bad})

        async def go():
            await V.prefetch([row], f)
            return await V.verify(row, f)
        res = run(go())
        assert res.verdict == "confirmed" and "batched" not in res.evidence, bad
        assert len(f.asked) == 2
    run(V.prefetch(None, f))
    run(V.prefetch([row], object()))


def test_batch_urls_stay_under_the_limit_with_the_id_list_in_both_gaston_fields():
    src = V._SOURCES[GAST]
    pins = [f"35{i:08d}" for i in range(150)]
    from foreclosure_scraper.verification.verifiers.elderly_disabled_sc_homestead import MAX_URL_CHARS
    chunks = V.chunk_ids(pins, lambda c: V.batch_url(src, c))
    assert [p for c in chunks for p in c] == pins and len(chunks) > 1
    assert all(len(V.batch_url(src, c)) <= MAX_URL_CHARS and len(c) <= V.PREFETCH_BATCH for c in chunks)
