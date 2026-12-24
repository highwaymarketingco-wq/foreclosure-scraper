"""elderly_disabled_sc_homestead: the York/Lexington/Spartanburg CAMA layers against the rows
counties_sc.{york,lexington,spartanburg}_homestead.py source (made-up parcels, no network)."""
from __future__ import annotations

import asyncio
import json

from foreclosure_scraper.verification import registry
from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.verifiers import elderly_disabled as buncombe
from foreclosure_scraper.verification.verifiers import elderly_disabled_sc_homestead as V

PID = "12345-01-001"


def _row(county="york", owner="SMITH, JOHN", **kw):
    r = {"state": "SC", "county": county, "parcel_id": PID, "owner_name": owner,
         "listing_type": "elderly_disabled", "source": f"counties_sc.{county}_homestead",
         "raw": {"gis_exempt": {"code": "HOMESTEAD", "tag": "sc_homestead_exemption"},
                "tax_relief": {"kind": "homestead_exemption", "basis": "sc_homestead_age65_disabled",
                              "deferred_value": None, "county": county.title()}}}
    r.update(kw)
    return r


def _layer_json(cfg: V._County, *, present: bool, owner: str = "SMITH, JOHN", id_field: str | None = None):
    id_field = id_field or cfg.id_fields[0]
    attrs = {id_field: PID, cfg.flag_field: cfg.flag_present if present else ("" if cfg.flag_field != "HomesteadNumber" else "A2")}
    for i, f in enumerate(cfg.owner_fields):
        attrs[f] = owner if i == 0 else None
    return json.dumps({"features": [{"attributes": attrs}]})


def _empty():
    return json.dumps({"features": []})


def _run(row, responses):
    f = ReplayFetcher(responses)
    return asyncio.run(V.verify(row, f)), f


def test_registered_and_shares_the_signal_without_overlapping_buncombes_applies():
    verifiers = {x.name: x for x in registry.discover()}
    v = verifiers["elderly_disabled_sc_homestead"]
    assert v.signal == "elderly_disabled" and v.governs and not v.wall
    # same SIGNAL as the Buncombe module, disjoint applies() (registry.py's own contract)
    assert verifiers["elderly_disabled"].signal == v.signal
    nc_row = {"state": "NC", "county": "Buncombe", "listing_type": "elderly_disabled", "raw": {}}
    sc_row = _row()
    assert buncombe.applies(nc_row) and not V.applies(nc_row)
    assert V.applies(sc_row) and not buncombe.applies(sc_row)


def test_applies_only_to_the_three_homestead_counties_with_a_claim():
    assert V.applies(_row("york"))
    assert V.applies(_row("lexington"))
    assert V.applies(_row("spartanburg"))
    assert not V.applies(_row("greenville"))                       # not one of the three
    assert not V.applies(_row("york", state="NC"))                 # wrong state
    assert not V.applies(_row("york", listing_type="tax_lien", raw={}))  # no claim carried
    # the claim shape alone is enough, even without listing_type (enrichment_tax_relief's path)
    assert V.applies(_row("york", listing_type="tax_lien"))


def test_confirmed_when_the_flag_is_present_and_owner_matches():
    for county in ("york", "lexington", "spartanburg"):
        cfg = V.COUNTIES[county]
        url = V.layer_url(cfg, cfg.id_fields[0], PID)
        r, f = _run(_row(county), {url: _layer_json(cfg, present=True)})
        assert r.verdict == "confirmed", county
        assert r.evidence["basis"] == "exemption_on_record"
        assert r.evidence["flag_present_today"] is True
        assert r.evidence["owner_match"] == "same"
        assert "SMITH" not in str(r.evidence)      # public ledger: no owner name leaked
        assert f.asked == [url]


def test_fallback_id_field_used_when_the_primary_finds_nothing():
    cfg = V.COUNTIES["york"]
    primary = V.layer_url(cfg, cfg.id_fields[0], PID)
    fallback = V.layer_url(cfg, cfg.id_fields[1], PID)
    r, f = _run(_row("york"), {primary: _empty(), fallback: _layer_json(cfg, present=True)})
    assert r.verdict == "confirmed" and f.asked == [primary, fallback]


def test_owner_differs_is_unconfirmed_never_refuted():
    cfg = V.COUNTIES["spartanburg"]
    url = V.layer_url(cfg, cfg.id_fields[0], PID)
    r, _ = _run(_row("spartanburg"), {url: _layer_json(cfg, present=True, owner="NEWCOMER, NORA")})
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "owner_differs_relief_present"
    assert r.evidence["flag_present_today"] is True


def test_stale_when_the_flag_is_absent_today_but_the_parcel_is_found():
    cfg = V.COUNTIES["lexington"]
    url = V.layer_url(cfg, cfg.id_fields[0], PID)
    r, _ = _run(_row("lexington"), {url: _layer_json(cfg, present=False)})
    assert r.verdict == "stale" and r.evidence["basis"] == "homestead_flag_cleared"
    assert r.evidence["flag_present_today"] is False


def test_parcel_not_found_and_layer_errors_are_unconfirmed():
    cfg = V.COUNTIES["york"]
    primary = V.layer_url(cfg, cfg.id_fields[0], PID)
    fallback = V.layer_url(cfg, cfg.id_fields[1], PID)
    r, f = _run(_row("york"), {primary: _empty(), fallback: _empty()})
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "parcel_not_in_county_layer"
    assert f.asked == [primary, fallback]

    r, _ = _run(_row("york"), {primary: json.dumps({"error": {"code": 500}})})
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "layer_unreadable"

    r, f = _run(_row("york"), {})     # no recording at all -> LookupError inside ReplayFetcher
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "layer_unreadable"

    r, f = _run(_row("york", parcel_id=None, raw={}), {})
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "parcel_unresolvable" and f.asked == []


def test_each_county_queries_its_own_scrapers_live_url_and_field_names():
    # pins against counties_sc.*_homestead.py's own constants (no import -- see module docstring)
    from foreclosure_scraper.scrapers.counties_sc import lexington_homestead as lex
    from foreclosure_scraper.scrapers.counties_sc import spartanburg_homestead as spt
    from foreclosure_scraper.scrapers.counties_sc import york_homestead as yrk
    assert V.COUNTIES["york"].layer_url == yrk.QUERY_URL
    assert V.COUNTIES["lexington"].layer_url == lex.QUERY_URL
    assert V.COUNTIES["spartanburg"].layer_url == spt.QUERY_URL


def test_an_absent_flag_on_another_owners_parcel_never_suppresses():
    """2026-12-24: 1,148 rows carried `stale` from a parcel whose owner was not the row's owner
    (map-snapped parcel ids shared by many addresses)."""
    cfg = V.COUNTIES["lexington"]
    url = V.layer_url(cfg, cfg.id_fields[0], PID)
    for owner in ("NEWCOMER, NORA", "SMITH, MARY"):                      # different, and partial (shared surname)
        r, _ = _run(_row("lexington"), {url: _layer_json(cfg, present=False, owner=owner)})
        assert r.verdict == "unconfirmed" and r.evidence["reason"] == "owner_differs_flag_absent", owner
        assert r.evidence["flag_present_today"] is False


def test_with_several_parcels_under_one_id_the_rows_own_owner_is_read():
    cfg = V.COUNTIES["lexington"]
    url = V.layer_url(cfg, cfg.id_fields[0], PID)
    other = json.loads(_layer_json(cfg, present=False, owner="NEWCOMER, NORA"))["features"][0]
    own = json.loads(_layer_json(cfg, present=True, owner="SMITH, JOHN"))["features"][0]
    r, _ = _run(_row("lexington"), {url: json.dumps({"features": [other, own]})})
    assert r.verdict == "confirmed" and r.evidence["owner_match"] == "same"


def _feats(cfg, *specs):
    return json.dumps({"features": [json.loads(_layer_json(cfg, present=p, owner=o))["features"][0] for p, o in specs]})


def test_among_several_parcels_of_the_owner_the_flag_on_any_of_them_counts():
    cfg = V.COUNTIES["spartanburg"]
    url = V.layer_url(cfg, cfg.id_fields[0], PID)
    r, _ = _run(_row("spartanburg"), {url: _feats(cfg, (False, "SMITH, JOHN"), (True, "SMITH, JOHN"))})
    assert r.verdict == "confirmed" and r.evidence["features"] == 2        # v1: stale, the first feature
    r, _ = _run(_row("spartanburg"), {url: _feats(cfg, (False, "SMITH, JOHN"), (False, "SMITH, JOHN"))})
    assert r.verdict == "stale"
    r, _ = _run(_row("spartanburg"), {url: _feats(cfg, (True, "SMITH, MARY"), (False, "NEWCOMER, NORA"))})
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "owner_partial_among_several_parcels"


def test_a_placeholder_parcel_id_is_never_asked_of_the_layer():
    r, f = _run(_row("spartanburg", parcel_id="0"), {})
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "parcel_unresolvable"


# ---------------------------------------------------------------------------
# prefetch(): many parcels in one IN (...) request, the same answers as one query per parcel
# ---------------------------------------------------------------------------
import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _empty_batch_cache():
    V._CACHE.clear()
    yield
    V._CACHE.clear()


def _attrs(cfg, pid, *, present, owner="SMITH, JOHN", id_field=None):
    a = json.loads(_layer_json(cfg, present=present, owner=owner, id_field=id_field))["features"][0]["attributes"]
    a[id_field or cfg.id_fields[0]] = pid
    return a


def _reply(*attrs, **extra):
    return json.dumps({"features": [{"attributes": a} for a in attrs], **extra})


def _single(cfg, pid, world, field=None):
    """What the layer answers `field='pid'` with, from `world` (a list of attribute dicts)."""
    field = field or cfg.id_fields[0]
    return _reply(*[a for a in world if a.get(field) == pid])


def _both_ways(county, rows, world, batch_replies):
    """(verdict, evidence) per row asked singly, then after prefetch(); plus the batched fetcher."""
    cfg = V.COUNTIES[county]
    singles = {}
    for r in rows:
        for fld in cfg.id_fields:
            singles[V.layer_url(cfg, fld, r["parcel_id"])] = _single(cfg, r["parcel_id"], world, fld)

    async def old():
        f = ReplayFetcher(singles)
        return [await V.verify(r, f) for r in rows]

    async def new():
        f = ReplayFetcher({**singles, **batch_replies})
        await V.prefetch(rows, f)
        n = len(f.asked)
        return [await V.verify(r, f) for r in rows], f, n

    a = asyncio.run(old())
    V._CACHE.clear()
    b, f, n = asyncio.run(new())
    return [(x.verdict, x.evidence) for x in a], [(x.verdict, x.evidence) for x in b], f, n


def _sans_batched(ev):
    return {k: v for k, v in ev.items() if k != "batched"}


def test_prefetch_gives_the_single_query_answer_for_every_kind_of_row():
    cfg = V.COUNTIES["york"]
    p0, p1 = cfg.id_fields
    rows = [_row("york", parcel_id=p) for p in ("A-1", "A-2", "A-3", "A-4", "A-5", "A-6")]
    world = [
        _attrs(cfg, "A-1", present=True),                                   # confirmed
        _attrs(cfg, "A-2", present=False),                                  # stale
        _attrs(cfg, "A-3", present=True, owner="NEWCOMER, NORA"),           # unconfirmed, other owner
        _attrs(cfg, "A-4", present=False, owner="NEWCOMER, NORA"),          # several features for one id
        _attrs(cfg, "A-4", present=True),
        _attrs(cfg, "A-6", present=True, id_field=p1),                      # only under the fallback id field
    ]                                                                       # A-5: on neither field
    ids = [r["parcel_id"] for r in rows]
    batch = {V.batch_url(cfg, p0, ids): _reply(*[a for a in world if a.get(p0) in ids]),
             V.batch_url(cfg, p1, ["A-5", "A-6"]): _reply(*[a for a in world if a.get(p1) in ("A-5", "A-6")])}
    old, new, f, n = _both_ways("york", rows, world, batch)
    assert [v for v, _ in old] == ["confirmed", "stale", "unconfirmed", "confirmed", "unconfirmed", "confirmed"]
    assert old[4][1]["reason"] == "parcel_not_in_county_layer" and old[3][1]["features"] == 2
    assert [(v, _sans_batched(e)) for v, e in new] == old
    assert all(e.get("batched") is True for _, e in new)
    assert n == 2 and len(f.asked) == 2          # two requests for six rows, none after prefetch
    assert len(V._CACHE) == 0                    # every filed answer was used up


def test_rows_sharing_one_parcel_id_are_all_answered_from_one_filed_reply():
    cfg = V.COUNTIES["lexington"]
    rows = [_row("lexington", parcel_id="L-1"), _row("lexington", parcel_id="L-1", owner="NEWCOMER, NORA")]
    world = [_attrs(cfg, "L-1", present=True)]
    old, new, f, n = _both_ways("lexington", rows, world,
                                {V.batch_url(cfg, cfg.id_fields[0], ["L-1"]): _reply(*world)})
    assert [v for v, _ in old] == ["confirmed", "unconfirmed"]
    assert [(v, _sans_batched(e)) for v, e in new] == old and len(f.asked) == 1 and len(V._CACHE) == 0


@pytest.mark.parametrize("extra", [{"exceededTransferLimit": True}, {"error": {"code": 400, "message": "x"}}])
def test_a_truncated_or_error_reply_files_nothing_and_verify_asks_singly(extra):
    """A cut reply lists A-1 only. Read as whole, A-2 would be `parcel_not_in_county_layer`."""
    cfg = V.COUNTIES["spartanburg"]
    rows = [_row("spartanburg", parcel_id="A-1"), _row("spartanburg", parcel_id="A-2")]
    world = [_attrs(cfg, "A-1", present=True), _attrs(cfg, "A-2", present=True)]
    cut = {V.batch_url(cfg, cfg.id_fields[0], ["A-1", "A-2"]): _reply(world[0], **extra)}
    old, new, f, n = _both_ways("spartanburg", rows, world, cut)
    assert [v for v, _ in old] == ["confirmed", "confirmed"]
    assert new == old                                    # no `batched` key: nothing came from the batch
    assert n == 1 and len(f.asked) == 3 and len(V._CACHE) == 0


def test_a_reply_as_long_as_the_servers_page_is_treated_as_cut():
    cfg = V.COUNTIES["york"]
    row = _row("york", parcel_id="A-1")
    many = [_attrs(cfg, "A-1", present=True)] * V.TRUNCATION_FLOOR
    f = ReplayFetcher({V.batch_url(cfg, cfg.id_fields[0], ["A-1"]): _reply(*many)})
    asyncio.run(V.prefetch([row], f))
    assert len(V._CACHE) == 0
    assert V.complete_attrs(json.loads(_reply(*many[:-1]))) is not None


def test_a_feature_that_is_not_exactly_a_queried_id_files_nothing():
    cfg = V.COUNTIES["york"]
    p0 = cfg.id_fields[0]
    rows = [_row("york", parcel_id="ab-1"), _row("york", parcel_id="A-2")]
    for returned in ("AB-1", "ab-1 ", "ZZ-9"):           # case-insensitive / padded / unasked-for
        V._CACHE.clear()
        f = ReplayFetcher({V.batch_url(cfg, p0, ["ab-1", "A-2"]): _reply(_attrs(cfg, returned, present=True))})
        asyncio.run(V.prefetch(rows, f))
        assert len(V._CACHE) == 0, returned


def test_ids_that_cannot_be_batched_are_left_to_the_single_query():
    assert V.batchable_ids(["A-1", "", "O'NEIL", "A-1", "a-1", "B 2", "B2", "007", "7", "C-3"]) == ["C-3"]
    cfg = V.COUNTIES["york"]
    rows = [_row("york", parcel_id="O'NEIL"), _row("york", parcel_id="0"), _row("york", parcel_id=None),
            _row("greenville", parcel_id="G-1")]
    f = ReplayFetcher({})
    asyncio.run(V.prefetch(rows, f))
    assert f.asked == [] and len(V._CACHE) == 0


def test_prefetch_never_raises_and_a_failed_request_falls_back():
    cfg = V.COUNTIES["york"]
    row = _row("york", parcel_id="A-1")
    single = {V.layer_url(cfg, cfg.id_fields[0], "A-1"): _reply(_attrs(cfg, "A-1", present=True))}
    burl = V.batch_url(cfg, cfg.id_fields[0], ["A-1"])
    for bad in (RuntimeError("HTTP 500"), "<html>busy</html>", "[]", '{"features": null}',
                '{"features": [{"attributes": null}]}', None):
        V._CACHE.clear()
        f = ReplayFetcher(single if bad is None else {**single, burl: bad})   # None: no recording at all

        async def go():
            await V.prefetch([row], f)
            return await V.verify(row, f)
        r = asyncio.run(go())
        assert r.verdict == "confirmed" and "batched" not in r.evidence, bad
        assert f.asked == [burl, V.layer_url(cfg, cfg.id_fields[0], "A-1")]
    asyncio.run(V.prefetch(None, ReplayFetcher({})))
    asyncio.run(V.prefetch([{"county": "york", "parcel_id": "A-1"}], object()))   # a client with no get_json


def test_a_long_id_list_is_cut_into_urls_under_the_limit_and_the_cache_is_bounded():
    cfg = V.COUNTIES["spartanburg"]
    ids = [f"7-{i:02d}-00-{i:03d}.00" for i in range(250)]
    chunks = V.chunk_ids(ids, lambda c: V.batch_url(cfg, cfg.id_fields[0], c))
    assert [i for c in chunks for i in c] == ids
    assert all(len(c) <= V.PREFETCH_BATCH and len(V.batch_url(cfg, cfg.id_fields[0], c)) <= V.MAX_URL_CHARS
               for c in chunks)
    c = V.BatchCache(max_entries=3, max_age_s=60)
    for i in range(10):
        c.put(i, [i])
    assert len(c) == 3 and c.take(0) is None and c.take(9) == [9] and c.take(9) is None
    c.put("k", [], uses=2)
    assert c.take("k") == [] and c.take("k") == [] and c.take("k") is None
    old = V.BatchCache(max_age_s=-1)
    old.put("k", [1])
    assert old.take("k") is None and len(old) == 0
