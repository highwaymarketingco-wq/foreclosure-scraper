"""Bertie County NC MontyData.zip (MONTYDATA.dbf) -> raw['rollback_exposure']. The real
GEOPIN 6950648063 read live 2026-12-03 (LANDVAL $139,207 + BLDGVAL $74,515 - DEFRVAL $75,323 =
TAXVAL $138,399, exact) is used below as the nonzero-deferral fixture row; this test suite's
own parse_deferrals() fixture builds a real minimal binary .dbf (struct-packed, matching the
dBASE III+ layout this module's own reader parses), rather than mocking the parser away."""
from __future__ import annotations

import struct
import zipfile
from datetime import datetime
from io import BytesIO

import pytest

from foreclosure_scraper.enrichment_bertie_rollback_exposure import (
    _already_done, _board_pin10, _compact_pin, _is_bertie_nc, build_rollback_block,
    enrich_bertie_rollback_exposure, parse_deferrals,
)
from foreclosure_scraper.models import Listing, ListingType, PropertyKind


def _build_dbf(fields: list[tuple[str, str, int]], rows: list[list]) -> bytes:
    """A minimal real dBASE III+ .dbf: 32-byte header, one 32-byte descriptor per field,
    the 0x0D terminator, then fixed-width records -- the SAME layout this module's own
    `_read_dbf_fields`/`_dbf_rows` parse, not a mock."""
    record_size = 1 + sum(length for (_, _, length) in fields)
    header_size = 32 + 32 * len(fields) + 1
    header = struct.pack("<BBBBIHH20x", 0x03, 26, 1, 1, len(rows), header_size, record_size)
    descriptors = b""
    for (name, ftype, length) in fields:
        name_bytes = name.encode("ascii")[:11].ljust(11, b"\x00")
        descriptors += name_bytes + ftype.encode("ascii") + b"\x00" * 4 + bytes([length, 0]) + b"\x00" * 14
    body = b""
    for row in rows:
        rec = b" "  # not deleted
        for (value, (_, _, length)) in zip(row, fields):
            s = "" if value is None else str(value)
            rec += s.encode("utf-8")[:length].ljust(length, b" ")
        body += rec
    return header + descriptors + b"\x0d" + body + b"\x1a"


def _montydata_zip(rows: list[list]) -> bytes:
    fields = [("GEOPIN", "C", 20), ("GEOPINF10", "C", 20), ("LANDVAL", "N", 10),
              ("BLDGVAL", "N", 10), ("DEFRVAL", "N", 10), ("TAXVAL", "N", 10)]
    dbf = _build_dbf(fields, rows)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("MONTYDATA.dbf", dbf)
        z.writestr("MONTYDATA.cpg", "UTF-8")
    return buf.getvalue()


def _li(parcel_id, county="Bertie", state="NC", **kw) -> Listing:
    now = datetime.utcnow()
    return Listing(source="counties_nc.test", source_url="https://x/1",
                   listing_type=ListingType.TAX_LIEN, property_kind=PropertyKind.UNKNOWN,
                   county=county, state=state, owner_name="OWNER", parcel_id=parcel_id,
                   first_seen=now, last_seen=now, raw=kw.pop("raw", {}), **kw)


def test_compact_pin_strips_nondigits():
    assert _compact_pin("6950-64-8063") == "6950648063"
    assert _compact_pin(None) == ""


def test_board_pin10_takes_the_real_pin_and_drops_this_boards_own_zero_padding():
    # live-confirmed real pair (parcel_cache.py's own bertie.sqlite, same owner/parcel):
    # board parcel_id "686387840200000" <-> GEOPIN "6863878402".
    assert _board_pin10("686387840200000") == "6863878402"
    assert _board_pin10("6863878402") == "6863878402"
    assert _board_pin10("short") == ""


def test_is_bertie_nc_requires_the_right_county_and_state():
    assert _is_bertie_nc(_li("686387840200000"))
    assert not _is_bertie_nc(_li("686387840200000", county="Currituck"))
    assert not _is_bertie_nc(_li("686387840200000", state="SC"))


def test_rollback_block_never_invents_a_zero_or_missing_deferral():
    assert build_rollback_block({"deferred_value": 0}) is None
    assert build_rollback_block({"deferred_value": None}) is None
    # real live row: GEOPIN 6950648063, LANDVAL 139207 + BLDGVAL 74515 - DEFRVAL 75323 = TAXVAL 138399
    got = build_rollback_block({"deferred_value": 75323.0, "market_value": 213722.0,
                                "taxable_value": 138399.0})
    assert got["deferred_value"] == 75323.0
    assert got["county"] == "Bertie" and got["state"] == "NC"
    assert got["rollback_years"] == 4
    assert got["land_value"] == 213722.0
    assert got["taxable_value"] == 138399.0
    assert got["estimate_is_floor"] is True


def test_already_done_requires_a_real_dollar_value_not_a_flag_marker():
    assert not _already_done({})
    assert not _already_done({"rollback_exposure": {"presentval": "Y", "deferred_value": None}})
    assert _already_done({"rollback_exposure": {"deferred_value": 75323.0}})


def test_parse_deferrals_reads_a_real_minimal_dbf_and_keeps_only_real_deferrals():
    zbytes = _montydata_zip([
        # GEOPIN, GEOPINF10, LANDVAL, BLDGVAL, DEFRVAL, TAXVAL
        ["6859878475", "6859878475", 3379, 0, 0, 3379],          # no deferral (DEFRVAL==0)
        ["6950648063", "6950648063", 139207, 74515, 75323, 138399],  # real live deferral
        ["badpin", "badpin", 50000, 0, 10000, 40000],             # pin too short, skipped
    ])
    by_pin = parse_deferrals(zbytes)
    assert set(by_pin) == {"6950648063"}
    rec = by_pin["6950648063"]
    assert rec["deferred_value"] == 139207.0 + 74515.0 - 138399.0
    assert rec["market_value"] == 213722.0
    assert rec["taxable_value"] == 138399.0


@pytest.mark.asyncio
async def test_a_matched_parcel_gets_rollback_exposure(monkeypatch):
    import foreclosure_scraper.enrichment_bertie_rollback_exposure as mod

    async def _fake_fetch(c):
        return {"6950648063": {"deferred_value": 75323.0, "market_value": 213722.0,
                               "taxable_value": 138399.0}}

    monkeypatch.setattr(mod, "fetch_deferrals", _fake_fetch)
    li = _li("695064806300000")  # pin10 == "6950648063" + this board's own 5-zero padding
    stats = await enrich_bertie_rollback_exposure([li])
    assert stats["matched"] == 1
    assert li.raw["rollback_exposure"]["deferred_value"] == 75323.0


@pytest.mark.asyncio
async def test_a_parcel_with_no_hit_gets_no_fabricated_record(monkeypatch):
    import foreclosure_scraper.enrichment_bertie_rollback_exposure as mod

    async def _fake_fetch(c):
        return {}

    monkeypatch.setattr(mod, "fetch_deferrals", _fake_fetch)
    li = _li("695064806300000")
    await enrich_bertie_rollback_exposure([li])
    assert "rollback_exposure" not in li.raw


@pytest.mark.asyncio
async def test_an_existing_real_rollback_record_is_never_re_targeted(monkeypatch):
    import foreclosure_scraper.enrichment_bertie_rollback_exposure as mod
    called = {"n": 0}

    async def _fake_fetch(c):
        called["n"] += 1
        return {}

    monkeypatch.setattr(mod, "fetch_deferrals", _fake_fetch)
    li = _li("695064806300000", raw={"rollback_exposure": {"deferred_value": 1000.0}})
    stats = await enrich_bertie_rollback_exposure([li])
    assert stats["eligible"] == 0
    assert called["n"] == 0


@pytest.mark.asyncio
async def test_a_failed_fetch_never_crashes_the_run(monkeypatch):
    import foreclosure_scraper.enrichment_bertie_rollback_exposure as mod

    async def _fake_fetch(c):
        raise RuntimeError("boom")

    monkeypatch.setattr(mod, "fetch_deferrals", _fake_fetch)
    li = _li("695064806300000")
    stats = await enrich_bertie_rollback_exposure([li])
    assert stats["errors"] == 1
    assert "rollback_exposure" not in li.raw
