"""Prison and incarceration backfills save each row's OWN result by row id (2026-12-23).

Before: one row per key was looked up and the result patched by key, so on a parcel number
held by rows with different owners, one owner's match (or "checked, no match" stamp) was
written to all of them."""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from foreclosure_scraper import board_db, patch_identity
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing

REPO = Path(__file__).resolve().parents[1]


def _row(owner, street, parcel="P-100", state="NC", county="Mecklenburg"):
    return Listing(source="t.permits", source_url=f"https://x.test/{street.replace(' ', '-')}",
                   state=state, county=county, parcel_id=parcel, street_address=street,
                   owner_name=owner, raw={"owner_mailing": {"owner": owner}})


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    docs = tmp_path / "docs"
    docs.mkdir(parents=True)
    seed = [_row("ROYAL CAB INC", "4903 The Plaza"), _row("Kelly Grice", "4907 The Plaza"),
            _row("Solo Owner", "1 Elm St", parcel="P-200"),
            _row("Out Of State", "9 Far Rd", parcel="P-300", state="VA", county="Henry")]
    wa.write_artifact(seed, {"notes": "seed"}, docs_dir=docs)
    monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
    board_db.import_from_docs(docs)
    yield docs
    board_db._BOUND_CACHE.clear()


def _board():
    with board_db.closing(board_db.connect()) as c:
        return {json.loads(d)["owner_name"]: (i, k, json.loads(d)) for i, k, d in
                c.execute("SELECT id, dedupe_key, doc FROM listings").fetchall()}


WATCH = ("bop_federal", "bop_check")


def test_every_wanted_row_is_kept_under_its_own_id_even_on_a_shared_key(db):
    by_id, before, key_of = patch_identity.select_rows_by_id(
        board_db.iter_records_with_ids(), ("NC", "SC"), ("owner_mailing",) + WATCH, WATCH)
    b = _board()
    assert len(by_id) == 3 and b["Out Of State"][0] not in by_id
    a, k = b["ROYAL CAB INC"][0], b["Kelly Grice"][0]
    assert key_of[a] == key_of[k]
    assert by_id[a].raw["owner_mailing"]["owner"] != by_id[k].raw["owner_mailing"]["owner"]
    # the old helper kept only one of the two
    keyed, _, _ = patch_identity.select_patchable(
        board_db.iter_records(), ("NC", "SC"), ("owner_mailing",) + WATCH, WATCH)
    assert len(keyed) == 2


def test_a_match_for_one_owner_is_written_only_to_that_owners_row(db):
    by_id, before, key_of = patch_identity.select_rows_by_id(
        board_db.iter_records_with_ids(), ("NC", "SC"), WATCH, WATCH)
    b = _board()
    grice, cab = b["Kelly Grice"][0], b["ROYAL CAB INC"][0]
    by_id[grice].raw["bop_federal"] = {"matched_name": "KELLY GRICE"}
    by_id[cab].raw["bop_check"] = {"name": "ROYAL CAB", "result": "no_match"}
    patches = patch_identity.changed_patches_by_id(by_id, before, key_of, WATCH)
    assert set(patches) == {grice, cab}
    out = wa.patch_rows_by_id(patches, {"t": 1}, docs_dir=db)
    assert out["applied"] == 2 and out["stale"] == 0
    after = _board()
    assert after["Kelly Grice"][2]["raw"]["bop_federal"] == {"matched_name": "KELLY GRICE"}
    assert not after["ROYAL CAB INC"][2]["raw"].get("bop_federal")
    assert after["ROYAL CAB INC"][2]["raw"]["bop_check"]["name"] == "ROYAL CAB"
    assert not after["Kelly Grice"][2]["raw"].get("bop_check")
    assert not after["Solo Owner"][2]["raw"].get("bop_check")        # unchanged rows untouched


def test_a_row_whose_key_moved_since_it_was_read_is_not_written(db):
    by_id, before, key_of = patch_identity.select_rows_by_id(
        board_db.iter_records_with_ids(), ("NC",), WATCH, WATCH)
    solo = _board()["Solo Owner"][0]
    by_id[solo].raw["bop_check"] = {"result": "no_match"}
    key_of[solo] = "parcel:NC:mecklenburg:somethingelse"
    out = wa.patch_rows_by_id(patch_identity.changed_patches_by_id(by_id, before, key_of, WATCH),
                              {"t": 1}, docs_dir=db)
    assert out["stale"] == 1 and out["applied"] == 0


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("script,enricher,block,check", [
    ("backfill_bop_federal", "enrich_bop_federal", "bop_federal", "bop_check"),
    ("backfill_incarceration", "enrich_incarceration", "incarceration", "incarceration_check"),
])
def test_the_script_saves_each_owners_own_result(db, monkeypatch, tmp_path, script, enricher,
                                                 block, check):
    mod = _load(script)
    monkeypatch.setattr(mod, "REPO", db.parent)
    seen = []

    async def fake(listings, **kw):
        for li in listings:
            owner = li.raw["owner_mailing"]["owner"]   # where the real enrichers read it
            seen.append(owner)
            if owner == "Kelly Grice":
                li.raw[block] = {"matched_name": "KELLY GRICE"}
            else:
                li.raw[check] = {"name": owner, "result": "no_match"}
        return {"selected": len(listings)}

    monkeypatch.setattr(mod, enricher, fake)
    # main() sets this itself under --allow-large; set it here so monkeypatch restores it
    monkeypatch.setenv("BOARD_PATCH_ALLOW_LARGE", "1")
    monkeypatch.setattr(sys, "argv", [script, "--allow-large", "--rest-hours", "0"])
    assert mod.main() == 0
    assert sorted(seen) == ["Kelly Grice", "ROYAL CAB INC", "Solo Owner"]   # both owners looked up
    after = _board()
    assert after["Kelly Grice"][2]["raw"][block] == {"matched_name": "KELLY GRICE"}
    assert not after["ROYAL CAB INC"][2]["raw"].get(block)
    assert after["ROYAL CAB INC"][2]["raw"][check]["name"] == "ROYAL CAB INC"
    assert not after["Kelly Grice"][2]["raw"].get(check)
