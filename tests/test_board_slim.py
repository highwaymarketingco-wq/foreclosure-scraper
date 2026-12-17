"""SLIM-V1 — the additive mobile payload, and the invariants that keep it safe.

docs/listings_slim.json(.gz) is a DERIVATIVE. listings.json + listings_detail.json
are together the only full-fidelity board on disk (both gitignored, only the .gz
twins committed), and three unattended launchd jobs re-serialize that board every
day with no human in the loop. So the tests that matter most here are not "is the
slim file correct" — they are:

  * listings.json / listings_detail.json bytes are UNCHANGED by slim emission
  * the load_board -> write_artifact round-trip still preserves every raw key
  * load_board NEVER reads the slim file, whatever it contains
  * the prior-sidecar safety net survives on a machine holding ONLY the .gz twins

Plus the drift guard: the projection is written twice, once here and once in
docs/dashboard.js, and test_slim_allowlist_matches_client parses the JS to prove
the two copies still agree.
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path

import pytest

from foreclosure_scraper import board_parts, web_artifact
from foreclosure_scraper.models import Listing, ListingType
from foreclosure_scraper.web_artifact import (
    LAZY_DETAIL_KEYS,
    _emit_slim,
    _load_prior_details_by_key,
    _project_slim_record,
    _bulk_noise_sources,
    _is_bulk_noise_row,
    _bulk_noise_stub,
    _slim_payload_bytes,
    _LEAD_ENRICHMENT_RAW_KEYS,
    _BULK_NOISE_STUB_FIELDS,
    _SLIM_RAW,
    _SLIM_RAW_SCALARS,
    _SLIM_TOP,
    _SLIM_ACRE_KEYS,
    load_board,
    write_artifact,
)

DASHBOARD_JS = Path(__file__).resolve().parents[1] / "docs" / "dashboard.js"


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------

def _lead(i: int) -> Listing:
    """A lead carrying, on purpose: lazy-detail keys, allowlisted blocks,
    allowlisted-but-sub-filtered blocks, and blocks in NO allowlist at all
    (recorded_sales / eviction_market / images) — the last group is what the
    round-trip test is really about."""
    return Listing(
        source="x", source_url=f"u{i}", listing_type=ListingType.FORECLOSURE_SALE,
        state="NC", county="Gaston", parcel_id=f"P{i}", street_address=f"{i} Main St",
        city="Gastonia", owner_name=f"Owner {i}",
        description="Charming 3br. Vacant lot next door.",
        raw={
            # allowlisted, kept whole
            "grade": {"overall": "B", "overall_score": 81, "financial": "A"},
            "calc": {"arv_expected": 100000 + i, "confidence": "high"},
            # allowlisted, sub-filtered
            "owner_mailing": {"mailing": "PO Box 1", "absentee": True,
                              "owner": "SHOULD NOT SHIP", "out_of_state": False},
            "corroboration": {"court_confirmed": True, "label": "court",
                              "sources": ["a", "b"], "tier": 1, "multi_source": True},
            "lrcpwa": {"absentee": True, "mailing": {"state": "FL", "zip": "33101"},
                       "acreage": "2.5 acres"},
            "also_seen_in": [{"url": "https://a", "source": "s1", "note": "drop me"},
                             {"source": "s2"}],
            "life_events": ["estate_probate", "multiple_heirs"],
            "upset_bid": {"in_window": True, "days_remaining": 4},
            # allowlisted scalars
            "intent_score": 77, "intent_band": "hot", "sold_confirmed": False,
            # NOT in any slim allowlist — must survive the round-trip regardless
            "recorded_sales": [{"price": 123456, "date": "2024-01-01"}],
            "eviction_market": {"level": "high"},
            "images": {"primary": "https://img"},
            "tenure": {"years_held": 22, "long_tenure": True},
            "court_record": {"cause": "foreclosure"},
            # lazy-detail keys -> the sidecar
            "comps": [{"addr": f"{i} Elm", "sold_price": 200000 + i}],
            "vision": {"parsed": True, "blob": "x" * 50},
            "cama": {"heated_sqft": 1500},
        },
    )


def _read(p: Path):
    return json.loads(p.read_text())


def _slim_rows(docs: Path) -> list:
    """Every slim row, in board order: concatenates docs/listings_slim_part_NNN.json.gz
    (SLIM-PARTS-V1), the same way dashboard.js's loadBoardStreaming does for the client and
    the same way the board's own listings_part_NNN.json.gz are concatenated server-side.
    There is no single listings_slim.json to read any more — see web_artifact._write_slim_parts."""
    rows: list = []
    for p in board_parts.list_part_files(docs, web_artifact._SLIM_PART_PREFIX):
        rows.extend(json.loads(gzip.decompress(p.read_bytes())))
    return rows


def _write(tmp_path, leads, notes="t"):
    write_artifact(leads, {"notes": notes}, docs_dir=tmp_path)
    return (_read(tmp_path / "listings.json"),
            _read(tmp_path / "listings_detail.json"),
            _slim_rows(tmp_path))


# --------------------------------------------------------------------------
# (a) index alignment — i is the join across all three files
# --------------------------------------------------------------------------

def test_slim_is_index_aligned_with_listings_and_detail(tmp_path):
    leads = [_lead(0), _lead(1), _lead(2)]
    listings, details, slim = _write(tmp_path, leads)

    assert len(slim) == len(listings) == len(details) == 3

    # Same ORDER, not just the same length: index i must be the same lead in all
    # three files or the phone joins one property's detail onto another's card.
    for i, rec in enumerate(listings):
        assert slim[i]["source_url"] == rec["source_url"] == f"u{i}"
        assert slim[i]["street_address"] == rec["street_address"]
        assert details[i]["comps"][0]["addr"] == f"{i} Elm"


def test_every_slim_part_is_a_complete_gzip_json_array_on_its_own(tmp_path):
    """Mirrors test_payload_split.py's same-named check for the board's own parts (audit
    O1): since SLIM-PARTS-V1 (2026-12-16) there is no single listings_slim.json/.gz pair to
    compare byte-for-byte any more (web_artifact._write_slim_parts) -- each
    listings_slim_part_NNN.json.gz must instead be its own complete, independently valid
    gzip of a JSON array, and concatenating them in name order must equal exactly what
    _slim_rows() (== _project_slim_record applied to every row, in board order) returns."""
    _write(tmp_path, [_lead(0), _lead(1)])
    part_files = board_parts.list_part_files(tmp_path, web_artifact._SLIM_PART_PREFIX)
    assert part_files, "at least one slim part must be written"
    seen = []
    for p in part_files:
        arr = json.loads(gzip.decompress(p.read_bytes()))
        assert isinstance(arr, list), f"{p.name} is not a standalone JSON array"
        seen.extend(arr)
    assert seen == _slim_rows(tmp_path)
    assert len(seen) == 2


def test_run_meta_carries_the_board_block(tmp_path):
    _write(tmp_path, [_lead(i) for i in range(4)])
    meta = _read(tmp_path / "run_meta.json")
    # The slim payload's own two keys, pinned exactly. boardExpectedCount()
    # gates on schema === "slim-v1" and returns null for anything else, so a
    # rename here silently disables the client's record-count check.
    assert meta["board"]["schema"] == "slim-v1"
    assert meta["board"]["count"] == 4
    # Siblings are allowed and are asserted by their own owners — detail_shards
    # is added by the shard emitter (tests/test_detail_shards.py). What must
    # never happen is a sibling displacing or rewriting the two keys above.
    assert set(meta["board"]) - {"schema", "count"} <= {"detail_shards"}
    # count is the client's alignment check: slim.length must equal it.
    assert meta["board"]["count"] == meta["total"] == len(_slim_rows(tmp_path))


def test_slim_uses_compact_separators(tmp_path):
    """17.1 MB of the fat file is separator whitespace. The slim file pays none
    of it. (listings.json keeps its default separators — its bytes must not
    change — so this must NOT be asserted there.)"""
    _write(tmp_path, [_lead(0)])
    part_files = board_parts.list_part_files(tmp_path, web_artifact._SLIM_PART_PREFIX)
    text = gzip.decompress(part_files[0].read_bytes()).decode("utf-8")
    assert '", "' not in text and '": ' not in text
    assert (tmp_path / "listings.json").read_text().count('", "') > 0


# --------------------------------------------------------------------------
# (b) THE ROUND-TRIP PROOF — this test stands between us and permanently
#     destroying the enrichment on 38,500 leads.
# --------------------------------------------------------------------------

def test_round_trip_preserves_every_raw_key(tmp_path):
    """write_artifact -> load_board -> write_artifact must not lose a single raw
    key, including the ~80 keys no allowlist anywhere mentions.

    The failure this guards is silent and permanent: a key that stops being
    written to listings.json OR listings_detail.json is absent from the next
    load_board(), so the next write_artifact re-serializes a lobotomized raw and
    the enrichment is gone. Nothing on disk can recover it.
    """
    lead = _lead(0)
    keys_in = set(lead.raw)
    assert keys_in & set(LAZY_DETAIL_KEYS), "fixture must exercise the sidecar split"

    write_artifact([lead], {"notes": "pass 1"}, docs_dir=tmp_path)
    board = load_board(tmp_path)
    assert len(board) == 1
    missing = keys_in - set(board[0].raw)
    assert not missing, f"load_board lost raw keys after one write: {sorted(missing)}"

    # And again — the incremental-writer path the three daily jobs actually take.
    write_artifact(board, {"notes": "pass 2"}, docs_dir=tmp_path)
    board2 = load_board(tmp_path)
    missing2 = keys_in - set(board2[0].raw)
    assert not missing2, f"raw keys lost on the second round trip: {sorted(missing2)}"
    assert board2[0].raw["recorded_sales"][0]["price"] == 123456
    assert board2[0].raw["comps"][0]["sold_price"] == 200000
    assert board2[0].raw["vision"]["parsed"] is True


def test_slim_emission_does_not_change_listings_or_detail_bytes(tmp_path, monkeypatch):
    """The authoritative files must come out byte-identical whether or not the
    slim payload is emitted. Slim runs after both are already on disk and never
    mutates `payload`; this is the permanent guard for that."""
    leads = [_lead(i) for i in range(5)]

    monkeypatch.setenv("FORECLOSURE_SLIM", "0")
    off = tmp_path / "off"
    write_artifact(leads, {"notes": "t"}, docs_dir=off)
    assert not board_parts.list_part_files(off, web_artifact._SLIM_PART_PREFIX)
    assert "board" not in _read(off / "run_meta.json")
    assert "slim_parts" not in _read(off / "run_meta.json")

    monkeypatch.delenv("FORECLOSURE_SLIM")
    on = tmp_path / "on"
    write_artifact(leads, {"notes": "t"}, docs_dir=on)
    assert board_parts.list_part_files(on, web_artifact._SLIM_PART_PREFIX)

    # the board's published form is the parts (audit O1), no longer one listings.json.gz
    for name in ("listings.json", "listings_part_000.json.gz",
                 "listings_detail.json", "listings_detail.json.gz"):
        assert (off / name).read_bytes() == (on / name).read_bytes(), name


def test_projection_never_mutates_the_payload_record():
    """`payload` is the object that becomes listings.json. The projector shares
    the '*' blocks by reference for size, so it must never write through them."""
    rec = json.loads(json.dumps({
        "source": "s", "description": "vacant land",
        "raw": {"grade": {"overall": "A"}, "calc": {"x": 1},
                "lrcpwa": {"absentee": True, "mailing": {"state": "FL"}},
                "helene": {"damaged_buildings": 2},
                "life_events": ["a", "b"], "gis": {"acreage": 3}},
    }))
    before = json.dumps(rec, sort_keys=True)
    _project_slim_record(rec)
    assert json.dumps(rec, sort_keys=True) == before


# --------------------------------------------------------------------------
# (c) every allowlisted key present in listings.json is present in slim
# --------------------------------------------------------------------------

def test_slim_carries_every_allowlisted_key_present_in_listings(tmp_path):
    listings, _details, slim = _write(tmp_path, [_lead(i) for i in range(3)])

    for i, rec in enumerate(listings):
        s = slim[i]
        for k in _SLIM_TOP:
            if k in rec:
                assert k in s, f"record {i}: top-level {k} dropped"
                assert s[k] == rec[k]

        raw, sraw = rec.get("raw") or {}, s.get("raw") or {}
        for k, subs in _SLIM_RAW.items():
            src = raw.get(k)
            if src is None:
                continue
            assert k in sraw, f"record {i}: raw.{k} dropped"
            if subs == "*":
                assert sraw[k] == src
            elif isinstance(src, dict):
                for sk in subs:
                    if sk in src:
                        assert sraw[k][sk] == src[sk], f"record {i}: raw.{k}.{sk}"
        for k in _SLIM_RAW_SCALARS:
            if k in raw:
                assert sraw.get(k) == raw[k], f"record {i}: raw.{k}"


def test_slim_drops_what_it_is_supposed_to_drop(tmp_path):
    _listings, _details, slim = _write(tmp_path, [_lead(0)])
    s = slim[0]
    # description is 6.1 MB on the real board and everything derived from it is
    # precomputed below — it must not ship.
    assert "description" not in s
    # sub-allowlisted blocks lose their un-listed sub-keys
    assert "owner" not in s["raw"]["owner_mailing"]
    assert "sources" not in s["raw"]["corroboration"]
    # blocks with no reader on a phone do not ship at all
    for k in ("recorded_sales", "images", "eviction_market", "tenure", "court_record"):
        assert k not in s["raw"], k
    # ...and neither do the lazy-detail keys, which live in the sidecar
    for k in LAZY_DETAIL_KEYS:
        assert k not in s["raw"], k
    # blocks kept whole stay whole
    assert s["raw"]["grade"] == {"overall": "B", "overall_score": 81, "financial": "A"}


def test_slim_precomputes_what_the_client_derived_from_description(tmp_path):
    _listings, _details, slim = _write(tmp_path, [_lead(0)])
    s = slim[0]
    # kw_vacant: replaces the three description probes in _catOf(), which decide
    # land vs residential and therefore which buyers match.
    assert s["kw_vacant"] is True
    # acres: the 12-way probe flattened (here from lrcpwa.acreage="2.5 acres")
    assert s["raw"]["acres"] == 2.5
    # lrcpwa.mail_state: flattened from lrcpwa.mailing.state
    assert s["raw"]["lrcpwa"]["mail_state"] == "FL"
    assert "mailing" not in s["raw"]["lrcpwa"]
    # life_events: an int, because the client only ever reads .length
    assert s["raw"]["life_events"] == 2
    # also_seen_in: trimmed to {url, source}, absent sub-keys stay absent
    assert s["raw"]["also_seen_in"] == [{"url": "https://a", "source": "s1"},
                                        {"source": "s2"}]


def test_helene_placard_is_precomputed_from_the_description(tmp_path):
    """Asheville Helene leads carry the placard in prose, not in the dedup meta.
    The client regexed `description` for it; with description gone, the slim file
    must already have it or the damage chip vanishes on every phone."""
    lead = Listing(source="counties_nc.asheville_helene", source_url="h1",
                   listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Buncombe",
                   street_address="9 Ridge Rd",
                   description="Helene damage: Red placard - 65% loss reported.",
                   raw={"grade": {"overall": "C"}})
    _listings, _details, slim = _write(tmp_path, [lead])
    assert slim[0]["raw"]["helene"]["worst_placard"] == "Red"
    assert slim[0]["raw"]["helene"]["worst_damage_pct"] == 65


def test_projector_is_idempotent(tmp_path):
    """A LEAN client runs projectRecord over whatever it fetched. Applied to an
    already-slim record it must be a no-op, which is what lets ONE client code
    path read both the slim and the fat file."""
    _listings, _details, slim = _write(tmp_path, [_lead(0), _lead(1)])
    for s in slim:
        assert _project_slim_record(json.loads(json.dumps(s))) == s


def test_no_derived_field_is_fabricated_when_the_source_is_absent():
    """Absence must stay absence. A bare record must not sprout an acres value,
    a mail_state, or a helene block out of nothing."""
    out = _project_slim_record({"source": "s", "raw": {}})
    # no description in hand -> no kw_vacant claim at all. The client's projector
    # does the same, which is what keeps it a strict fixed point on this output.
    assert "kw_vacant" not in out
    assert _project_slim_record({"source": "s", "description": "3br ranch"})["kw_vacant"] is False
    assert "acres" not in out["raw"]
    assert "helene" not in out["raw"]
    assert "life_events" not in out["raw"]
    out2 = _project_slim_record({"source": "s"})
    assert "raw" not in out2


def test_block_existence_survives_an_empty_sub_key_filter():
    """Several client call sites test a block for EXISTENCE rather than reading
    it (raw.upset_bid, raw.bankruptcy). A block present upstream must therefore
    still be emitted even when none of its sub-keys survive."""
    out = _project_slim_record({"source": "s", "raw": {"upset_bid": {"unknown_key": 1},
                                                      "bankruptcy": {"nope": 2}}})
    assert out["raw"]["upset_bid"] == {}
    assert out["raw"]["bankruptcy"] == {}


# --------------------------------------------------------------------------
# (c2) bulk-noise stub — the lighter treatment for untriaged bulk sources
# --------------------------------------------------------------------------

_BULK_SRC = "counties_generic.some_bulk_source"


def test_bulk_noise_sources_threshold(monkeypatch):
    monkeypatch.setattr(web_artifact, "_BULK_SOURCE_ROW_THRESHOLD", 3)
    sources = ["a", "a", "a", "b", "b", None, "a"]
    assert _bulk_noise_sources(sources) == frozenset({"a"})


def test_is_bulk_noise_row_scope_and_signal():
    bulk = frozenset({_BULK_SRC})
    # bulk source, never enriched, no sale signal of its own -> noise
    assert _is_bulk_noise_row({"source": _BULK_SRC}, bulk) is True
    # not a bulk source at all -> never noise, however it looks otherwise.
    # This is the scope line: a hand-curated source is untouched no matter what.
    assert _is_bulk_noise_row({"source": "hand_curated"}, bulk) is False
    # bulk source but already through lead enrichment (any ONE of the bundle
    # present) -> not noise, a real triaged lead
    for key in _LEAD_ENRICHMENT_RAW_KEYS:
        rec = {"source": _BULK_SRC, "raw": {key: {"x": 1}}}
        assert _is_bulk_noise_row(rec, bulk) is False, key
    # bulk source, unenriched, but carries its own sale signal -> not noise
    assert _is_bulk_noise_row({"source": _BULK_SRC, "sale_date": "2026-01-01"}, bulk) is False
    assert _is_bulk_noise_row({"source": _BULK_SRC, "auction_status": "scheduled"}, bulk) is False


def test_bulk_noise_stub_shape():
    rec = {
        "source": _BULK_SRC, "source_url": "https://shared-portal/x",
        "owner_name": "Jane Doe", "defendant": "John Doe",
        "street_address": "1 Main St", "parcel_id": "P1",
        "description": "vacant lot",
        "raw": {"calc": {"arv": 1}, "grade": {"overall": "A"}, "equity": {"x": 1}},
    }
    stub = _bulk_noise_stub(rec)
    assert "raw" not in stub          # calc/grade/equity all gone — omitted, not sub-allowlisted
    assert "source_url" not in stub
    assert "owner_name" not in stub
    assert "defendant" not in stub
    assert stub["street_address"] == "1 Main St"
    assert stub["parcel_id"] == "P1"
    assert stub["kw_vacant"] is True  # precomputed from description, same helper as the full path
    assert set(stub) <= set(_BULK_NOISE_STUB_FIELDS) | {"kw_vacant"}


def test_project_slim_record_stubs_bulk_noise_rows_only():
    bulk = frozenset({_BULK_SRC})
    noise = {"source": _BULK_SRC, "street_address": "1 Main St", "owner_name": "Jane",
             "raw": {"calc": {"a": 1}, "grade": {"b": 2}, "equity": {"c": 3}}}

    out = _project_slim_record(noise, bulk)
    assert out == _bulk_noise_stub(noise)
    assert "raw" not in out

    # same row, bulk_sources omitted (every caller that hasn't been threaded
    # through yet): must be completely unaffected, not partially.
    out_default = _project_slim_record(dict(noise))
    assert out_default["raw"]["equity"] == {"c": 3}
    assert out_default["owner_name"] == "Jane"


def test_project_slim_record_drops_only_equity_for_enriched_bulk_rows():
    """A bulk-source row that passed enrichment (so it is NOT noise) still has
    no per-lead reason to carry the full equity block — but calc/grade/fullmer
    stay whole. This is deliberately the ONLY lever pulled for this population;
    extending it to calc/grade would be the exact thing rule 3 above warns
    against, applied to real triaged leads rather than inert ones."""
    bulk = frozenset({_BULK_SRC})
    enriched = {"source": _BULK_SRC, "owner_name": "Jane",
                "raw": {"calc": {"a": 1}, "grade": {"b": 2}, "equity": {"c": 3},
                        "fullmer": {"rank": 1}}}
    out = _project_slim_record(enriched, bulk)
    assert out["raw"]["calc"] == {"a": 1}
    assert out["raw"]["grade"] == {"b": 2}
    assert out["raw"]["fullmer"] == {"rank": 1}
    assert "equity" not in out["raw"]
    assert out["owner_name"] == "Jane"


def test_project_slim_record_never_touches_a_hand_curated_source():
    """The scope line again, from the full (non-stub) branch: bulk_sources
    being non-empty must never reach a source that isn't in it."""
    bulk = frozenset({_BULK_SRC})
    curated = {"source": "hand_curated", "raw": {"equity": {"c": 3}}}
    out = _project_slim_record(curated, bulk)
    assert out["raw"]["equity"] == {"c": 3}


def test_slim_payload_bytes_preserves_row_count_and_order(monkeypatch):
    """The real production threading: _slim_payload_bytes computes bulk_sources
    itself from `payload`. Index alignment is the real invariant under test —
    row count and order must be exactly payload's, whether or not a row got
    stubbed (listings_detail.json / detail_shards are joined to slim by array
    position; see _shard_record's and _rm_detail_shards's own docstrings)."""
    monkeypatch.setattr(web_artifact, "_BULK_SOURCE_ROW_THRESHOLD", 2)
    payload = [
        {"source": _BULK_SRC, "parcel_id": "noise-1"},
        {"source": _BULK_SRC, "parcel_id": "noise-2",
         "raw": {"fullmer": {"rank": 1}, "equity": {"x": 1}}},
        {"source": "hand_curated", "parcel_id": "curated-1"},
    ]
    out = json.loads(_slim_payload_bytes(payload))
    assert len(out) == len(payload) == 3
    assert out[0]["parcel_id"] == "noise-1" and "raw" not in out[0]
    assert out[1]["parcel_id"] == "noise-2"
    assert out[1]["raw"]["fullmer"] == {"rank": 1}
    assert "equity" not in out[1]["raw"]
    assert out[2]["source"] == "hand_curated"  # 1 row, below the threshold of 2 -> never bulk


def test_write_artifact_stubs_bulk_noise_rows_end_to_end(tmp_path, monkeypatch):
    """write_artifact()'s own inline per-row slim write (NOT _emit_slim, which
    nothing in production calls anymore — see republish_slim_only.py /
    streaming_shard_builder.py for the two scripts that actually regenerate
    slim at this board's real size) must thread bulk_sources through too."""
    monkeypatch.setattr(web_artifact, "_BULK_SOURCE_ROW_THRESHOLD", 2)
    noise1 = Listing(source="bulk_src", source_url="u1", listing_type=ListingType.FORECLOSURE_SALE,
                      state="NC", county="X", street_address="1 Main St", parcel_id="P1")
    noise2 = Listing(source="bulk_src", source_url="u2", listing_type=ListingType.FORECLOSURE_SALE,
                      state="NC", county="X", street_address="2 Main St", parcel_id="P2")
    curated = _lead(0)  # source="x", a single row -- never crosses the threshold
    _listings, _details, slim = _write(tmp_path, [noise1, noise2, curated])

    assert len(slim) == 3
    assert "raw" not in slim[0] and slim[0]["street_address"] == "1 Main St"
    assert "raw" not in slim[1] and slim[1]["street_address"] == "2 Main St"
    assert "raw" in slim[2]  # hand-curated source: untouched
    assert slim[2]["raw"]["grade"] == {"overall": "B", "overall_score": 81, "financial": "A"}


# --------------------------------------------------------------------------
# (d) load_board must NEVER read the slim file
# --------------------------------------------------------------------------

def test_load_board_ignores_listings_slim(tmp_path):
    """listings_slim_part_NNN.json.gz (SLIM-PARTS-V1) is an additive derivative and
    load_board is the read side of the authoritative board. If load_board ever grew a slim
    fallback, one write_artifact later the allowlist would BE the board and ~80 raw keys
    would be gone permanently. Garbage in a slim part must change nothing."""
    write_artifact([_lead(0), _lead(1)], {"notes": "t"}, docs_dir=tmp_path)
    expected = [li.model_dump(mode="json") for li in load_board(tmp_path)]
    slim_part_0 = tmp_path / (web_artifact._SLIM_PART_PREFIX + "000.json.gz")
    assert slim_part_0.exists(), "fixture must actually produce a slim part to corrupt"

    for junk in (b"[]",
                 b'[{"raw":{}},{"raw":{}}]',
                 b'{"not":"even an array"}',
                 b"this is not json at all"):
        slim_part_0.write_bytes(gzip.compress(junk))
        got = [li.model_dump(mode="json") for li in load_board(tmp_path)]
        assert got == expected, f"load_board was influenced by the slim part: {junk[:32]!r}"

    # and the real proof: full fidelity is still there behind the garbage
    board = load_board(tmp_path)
    assert board[0].raw["recorded_sales"] and board[0].raw["comps"]


def test_stale_slim_is_removed_when_emission_fails(tmp_path):
    """Index i is the join across all three files, and it only holds within one
    write_artifact call. A stale slim file beside a fresh board is a silently
    mis-joined board on a phone — worse than no slim file, because the client's
    404 fallback (stream the fat file) is a correct board.

    Exercises _emit_slim directly (dead in production since the board outgrew it, still
    covered here for its own single-file behavior -- see the SLIM-PARTS-V1 note above
    _write_slim_parts) rather than write_artifact, which no longer produces a single
    listings_slim.json at all to go stale in the first place."""
    count = _emit_slim(tmp_path, [{"raw": {"grade": {"overall": "A"}}}])
    assert count == 1
    assert (tmp_path / "listings_slim.json").exists()

    # A tuple dict KEY is one of the few things json.dumps still refuses:
    # `default=str` rescues unserializable values, never keys.
    count = _emit_slim(tmp_path, [{"raw": {"grade": {(1, 2): "x"}}}])
    assert count is None
    assert not (tmp_path / "listings_slim.json").exists()
    assert not (tmp_path / "listings_slim.json.gz").exists()


def test_write_artifact_removes_stale_slim_parts_when_emission_fails(tmp_path, monkeypatch):
    """The SLIM-PARTS-V1 equivalent of the _emit_slim test above, through the real
    write_artifact path: a slim part set from an earlier successful write must not survive
    beside a board for which THIS write's slim emission failed or was disabled."""
    write_artifact([_lead(0)], {"notes": "t"}, docs_dir=tmp_path)
    assert board_parts.list_part_files(tmp_path, web_artifact._SLIM_PART_PREFIX)

    monkeypatch.setenv("FORECLOSURE_SLIM", "0")
    write_artifact([_lead(0)], {"notes": "t"}, docs_dir=tmp_path)
    assert not board_parts.list_part_files(tmp_path, web_artifact._SLIM_PART_PREFIX)
    meta = _read(tmp_path / "run_meta.json")
    assert "board" not in meta and "slim_parts" not in meta


# --------------------------------------------------------------------------
# (e) the prior-sidecar safety net on a machine holding ONLY the .gz twins
# --------------------------------------------------------------------------

def _gz_only(docs: Path) -> None:
    """Simulate a fresh clone / cloud runner / disaster recovery: docs/listings.json
    and docs/listings_detail.json are gitignored, so only the .gz twins exist."""
    (docs / "listings.json").unlink()
    (docs / "listings_detail.json").unlink()
    assert (docs / "listings_part_000.json.gz").exists() and (docs / "listings_detail.json.gz").exists()
    assert not (docs / "listings.json.gz").exists(), "the single listings.json.gz is no longer written"


def test_prior_details_are_found_from_the_gz_twins_alone(tmp_path):
    write_artifact([_lead(0), _lead(1)], {"notes": "t"}, docs_dir=tmp_path)
    _gz_only(tmp_path)

    prior = _load_prior_details_by_key(tmp_path)
    assert prior, "safety net returned {} with only the committed .gz twins present"
    assert prior["u:u0"]["comps"][0]["sold_price"] == 200000
    assert prior["u:u0"]["vision"]["parsed"] is True


def test_gz_only_rewrite_does_not_wipe_the_sidecar(tmp_path):
    """The end-to-end version of the bug: on a gz-only machine the prior-sidecar
    backfill used to return {}, so a run that re-enriched nothing published
    details[i]={} for every lead — and the next load_board baked that in."""
    write_artifact([_lead(0), _lead(1)], {"notes": "t"}, docs_dir=tmp_path)
    _gz_only(tmp_path)

    # a naive pass: read the board back with no sidecar merge at all, rewrite
    from foreclosure_scraper import board_parts
    recs = board_parts.read_rows(tmp_path)         # the board is listings_part_NNN.json.gz now
    naive = [Listing.model_validate(d) for d in recs]
    assert not any(k in (naive[0].raw or {}) for k in LAZY_DETAIL_KEYS)
    write_artifact(naive, {"notes": "gz-only pass"}, docs_dir=tmp_path)

    detail = _read(tmp_path / "listings_detail.json")
    assert detail[0].get("comps"), "sidecar wiped on a machine holding only the .gz twins"
    assert detail[0]["comps"][0]["sold_price"] == 200000
    assert detail[1].get("vision", {}).get("parsed") is True


def test_prior_details_absent_board_still_returns_empty(tmp_path):
    assert _load_prior_details_by_key(tmp_path) == {}


# --------------------------------------------------------------------------
# drift guard — the projection is written twice and must agree
# --------------------------------------------------------------------------

def _js_literal(src: str, name: str):
    """Pull `const <name> = [...]` / `{...}` out of dashboard.js and JSON-decode
    it. Deliberately narrow: these blocks are flat string lists / string->string
    maps, so stripping // comments, quoting bare keys and dropping trailing
    commas is enough. If dashboard.js ever grows something richer here, this
    raises rather than silently passing."""
    anchor = src.index(f"const {name} = ")
    start = anchor + len(f"const {name} = ")
    opener = src[start]
    closer = {"[": "]", "{": "}"}[opener]
    depth, i, in_str = 0, start, False
    while i < len(src):
        c = src[i]
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                break
        i += 1
    body = src[start:i + 1]
    body = re.sub(r"//[^\n]*", "", body)                        # line comments
    body = re.sub(r"([{,]\s*)([A-Za-z_$][\w$]*)\s*:", r'\1"\2":', body)  # bare keys
    body = re.sub(r",(\s*[}\]])", r"\1", body)                  # trailing commas
    return json.loads(body)


@pytest.mark.skipif(not DASHBOARD_JS.exists(), reason="docs/dashboard.js not present")
def test_slim_allowlist_matches_client():
    """The projection exists twice: _project_slim_record here and projectRecord
    in docs/dashboard.js. They must not drift.

    If this fails, the CLIENT changed and this file has to follow — do not
    'fix' it by editing the expectation. A build-side allowlist wider than the
    client's just ships dead bytes; narrower, and a field the phone renders
    silently blanks out.
    """
    src = DASHBOARD_JS.read_text()
    assert list(_SLIM_TOP) == _js_literal(src, "_LEAN_TOP")
    assert list(_SLIM_RAW_SCALARS) == _js_literal(src, "_LEAN_RAW_SCALARS")
    assert list(_SLIM_ACRE_KEYS) == _js_literal(src, "_ACRE_KEYS")

    client_raw = _js_literal(src, "_LEAN_RAW")
    ours = {k: (v if v == "*" else list(v)) for k, v in _SLIM_RAW.items()}
    assert ours == client_raw
    # order matters too: it is the key order of every record in the slim file,
    # and a stable order is what keeps the committed .gz from churning.
    assert list(ours) == list(client_raw)


def test_slim_repairs_the_escape_artifact_in_owner_email():
    """owner_email must reach slim through the SAME repair _to_dict() already applies to the
    full board (enrichment_email_extract.normalized_owner_email_block, audit 2026-10-09
    column_accuracy) -- not the raw, frequently-wrong value. 'npat@x.test' is the real
    'pat@x.test' with a JSON-dump-newline artifact glued to the front; the fix must remove
    the leading 'n' because 'pat@x.test' (not 'npat@x.test') is present elsewhere in raw."""
    rec = {
        "raw": {
            "owner_email": {
                "emails": [{"email": "npat@x.test", "source": "scan", "classification": "other"}],
                "best_email": "npat@x.test",
                "best_classification": "other",
            },
            # the real address, unescaped, elsewhere in raw -- what repair_escape_artifact
            # cross-checks against to know 'n' was a dump artifact and not a real leading letter
            "liensnc": {"owner_text": "Owner: Pat Smith <pat@x.test>"},
        },
    }
    out = _project_slim_record(rec)
    oe = out["raw"]["owner_email"]
    assert oe["best_email"] == "pat@x.test"
    assert oe["best_classification"] == "owner"
    assert oe["emails"][0]["email"] == "pat@x.test"
    assert oe["emails"][0]["classification"] == "owner"


def test_slim_owner_email_with_no_repairable_artifact_passes_through():
    rec = {"raw": {"owner_email": {"email": "jane@example.com", "source": "liensnc_filing"}}}
    out = _project_slim_record(rec)
    assert out["raw"]["owner_email"]["email"] == "jane@example.com"


def test_slim_owner_email_absent_does_not_crash_or_add_the_key():
    out = _project_slim_record({"raw": {"grade": {"overall": "B"}}})
    assert "owner_email" not in out["raw"]


def test_slim_carries_dnc_scrub_as_a_plain_list():
    rec = {"raw": {"dnc_scrub": [
        {"phone": "8035550100", "dnc_status": "on_registry", "dnc_registered": True,
         "internal_dnc": False, "registry_as_of": "2026-11-01", "scrubbed_at": "2026-11-15"},
    ]}}
    out = _project_slim_record(rec)
    assert out["raw"]["dnc_scrub"] == rec["raw"]["dnc_scrub"]


def test_slim_owner_email_does_not_mutate_the_input_raw_dict():
    """normalized_owner_email_block returns a NEW dict -- the original rec['raw']['owner_email']
    must be untouched, same invariant _project_slim_record documents for every other block."""
    original = {"email": "npat@x.test", "source": "x"}
    rec = {"raw": {"owner_email": dict(original),
                   "liensnc": {"owner_text": "pat@x.test"}}}
    _project_slim_record(rec)
    assert rec["raw"]["owner_email"] == original
