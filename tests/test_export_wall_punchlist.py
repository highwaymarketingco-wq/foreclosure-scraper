"""scripts/export_wall_punchlist.py on made-up ledgers and a made-up board."""
from __future__ import annotations

import csv
import gzip
import importlib.util
import json
import types
from pathlib import Path

from foreclosure_scraper.verification.core import result
from foreclosure_scraper.verification.ledger import Ledger
from foreclosure_scraper.verification.registry import from_module

_SPEC = importlib.util.spec_from_file_location(
    "export_wall_punchlist", Path(__file__).resolve().parents[1] / "scripts" / "export_wall_punchlist.py")
ewp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ewp)


def _mod(name, signal, applies, wall=False):
    m = types.ModuleType(name)
    m.SIGNAL, m.VERSION, m.TTL_DAYS, m.WALL = signal, "v1", 30, wall
    m.applies = applies

    async def verify(row, client=None):
        return result(signal, "wall", {"reason": "fake walled portal", "card": "fake_card"},
                      version="v1", verifier=name)
    m.verify = verify
    return from_module(m, name)


def _row(parcel, source, lt="tax_lien", county="Testco", state="NC"):
    return {"state": state, "county": county, "parcel_id": parcel, "street_address": f"{parcel[-3:]} Sample Rd",
            "listing_type": lt, "source": source, "source_url": f"https://example.test/{parcel}", "raw": {}}


ROWS = {
    "wall": _row("1000000001", "fake.tax"),
    "unconf_blocked": _row("1000000002", "fake.tax"),
    "unconf_transient": _row("1000000003", "fake.tax"),
    "confirmed": _row("1000000004", "fake.tax"),
    "stale": _row("1000000005", "fake.tax"),
    "refuted": _row("1000000006", "fake.tax"),
    "never_checked_polite": _row("1000000007", "fake.tax"),
    "wall_unlabelled": _row("1000000008", "fake.court", lt="lis_pendens"),
    "uncovered": _row("1000000009", "fake.nothing", lt="foreclosure_sale"),
}


def _setup(tmp_path: Path):
    tax = _mod("fake_tax", "tax_lien", lambda r: r.get("source") == "fake.tax")
    court = _mod("fake_court_wall", "court_wall", lambda r: r.get("source") == "fake.court", wall=True)
    verifiers = [court, tax]
    led = Ledger("tax_lien")
    ans = {"wall": ("wall", {"reason": "rod_blocked", "blocked": "login_redirect"}),
           "unconf_blocked": ("unconfirmed", {"reason": "tenant_unhealthy",
                                               "tenant_health": "TenantDown: http_403: circuit blocked",
                                               "url": "https://portal.example.test/search"}),
           "unconf_transient": ("unconfirmed", {"reason": "tenant_unhealthy",
                                                 "tenant_health": "TenantDown: http_503 (2 failure(s))"}),
           "confirmed": ("confirmed", {}), "stale": ("stale", {}), "refuted": ("refuted", {})}
    for k, (verdict, ev) in ans.items():
        led.record(ROWS[k], result("tax_lien", verdict, ev, version="v1", verifier="fake_tax"),
                   ttl_days=30, keys=tax.ledger_keys(ROWS[k]))
    ldir = tmp_path / "ledgers"
    led.save(ldir / "tax_lien")
    board = tmp_path / "board.json.gz"
    with gzip.open(board, "wt", encoding="utf-8") as f:
        json.dump(list(ROWS.values()) + [ROWS["wall"]], f)      # a duplicate row: listed once
    return board, ldir, verifiers


def _run(tmp_path, board, ldir, verifiers):
    out = tmp_path / "out"
    s = ewp.export(board, ldir, out, tmp_path / "summary.json", verifiers=verifiers)
    return s, json.loads((out / "wall_punchlist.json").read_text()), out


def test_categories(tmp_path):
    board, ldir, verifiers = _setup(tmp_path)
    s, items, out = _run(tmp_path, board, ldir, verifiers)
    by_parcel = {it["parcel_id"]: it for it in items}
    assert set(by_parcel) == {"1000000001", "1000000002", "1000000008", "1000000009"}
    assert by_parcel["1000000001"]["wall_state"] == "recorded"
    assert by_parcel["1000000001"]["signal"] == "tax_lien"
    assert by_parcel["1000000002"]["wall_state"] == "unconfirmed_blocked"
    assert by_parcel["1000000002"]["checked_url"] == "https://portal.example.test/search"
    assert by_parcel["1000000008"]["wall_state"] == "not_yet_labelled"
    assert by_parcel["1000000008"]["wall_path"] == "fake_card"
    assert by_parcel["1000000009"]["category"] == "uncovered"
    assert all(it["ledger_key"].startswith("parcel:NC:testco:") for it in items)
    assert s["by_category"] == {"uncovered": 1, "wall": 3}
    with open(out / "wall_punchlist.csv", newline="") as f:
        assert len(list(csv.DictReader(f))) == 4


def test_idempotent(tmp_path):
    board, ldir, verifiers = _setup(tmp_path)
    _run(tmp_path, board, ldir, verifiers)
    a = [(tmp_path / "out" / n).read_bytes() for n in ("wall_punchlist.json", "wall_punchlist.csv")]
    sa = (tmp_path / "summary.json").read_bytes()
    _run(tmp_path, board, ldir, verifiers)
    b = [(tmp_path / "out" / n).read_bytes() for n in ("wall_punchlist.json", "wall_punchlist.csv")]
    assert a == b and sa == (tmp_path / "summary.json").read_bytes()


def test_blocked_evidence_rules():
    assert ewp.is_blocked_evidence({"reason": "login_redirect"})
    assert ewp.is_blocked_evidence({"http_status": 403})
    assert not ewp.is_blocked_evidence({"reason": "portal_unhealthy", "portal_health": "timeout"})
    assert not ewp.is_blocked_evidence({"reason": "tenant_unhealthy", "tenant_health": "http_503"})


def test_ready_marker(tmp_path):
    board, ldir, verifiers = _setup(tmp_path)
    s, items, out = _run(tmp_path, board, ldir, verifiers)
    mp = ewp.write_ready_marker(out, s, now="2026-10-11T00:00:00Z")
    m = json.loads(mp.read_text())
    assert m["kind"] == "wall_punchlist_ready" and m["listings"] == 4
    assert len(m["punchlist_sha256"]) == 64 and m["json"].endswith("wall_punchlist.json")


def test_sweep_chains_export(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "verification_sweep", Path(__file__).resolve().parents[1] / "scripts" / "verification_sweep.py")
    vs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(vs)
    calls = []

    class R:
        returncode, stdout, stderr = 0, "ready marker: x", ""
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd) or R())
    assert vs.export_punchlist(tmp_path / "listings.json.gz", tmp_path) == 0
    assert calls and "--ready-marker" in calls[0] and calls[0][1].endswith("export_wall_punchlist.py")
    monkeypatch.setenv("VERIFY_PUNCHLIST_EXPORT", "0")
    calls.clear()
    assert vs.export_punchlist(tmp_path / "x", tmp_path) == 0 and not calls


def test_spartanburg_very_poor_tier_is_self_attested_not_uncovered():
    """counties_sc.spartanburg_condemned's "very poor" tier (raw['distressed']=True, no
    raw['condemned']) is the county assessor's own CAMA condition code -- there is no separate
    third-party record to check it against, so it should never show as "uncovered"."""
    very_poor = {"state": "SC", "county": "Spartanburg", "source": "counties_sc.spartanburg_condemned",
                 "source_url": "https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0",
                 "raw": {"distressed": True}}
    assert ewp._skip_from_punchlist(very_poor) is True


def test_spartanburg_condemned_tier_is_not_self_attested():
    """The condemned tier (raw['condemned']=True) IS independently re-checked by
    code_enforcement_spartanburg.py, so it must stay eligible for the punchlist."""
    condemned = {"state": "SC", "county": "Spartanburg", "source": "counties_sc.spartanburg_condemned",
                 "source_url": "https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0",
                 "raw": {"distressed": True, "condemned": True}}
    assert ewp._skip_from_punchlist(condemned) is False


def test_stale_walled_stub_for_an_unwalled_source_is_dropped():
    """A synthetic walled://<source> stub row, written while spartanburg_condemned was walled,
    reflects a past state now that the source is confirmed not walled -- drop it from the
    punchlist view (the board row itself is untouched; this function never edits the board)."""
    stub = {"state": "SC", "county": "", "source": "counties_sc.spartanburg_condemned",
            "source_url": "walled://counties_sc.spartanburg_condemned", "raw": {}}
    assert ewp._skip_from_punchlist(stub) is True


def test_a_walled_stub_for_a_still_walled_source_is_not_dropped():
    """The stale-stub drop is scoped to sources confirmed un-walled -- a source still on the
    walled list must keep its stub rows visible."""
    stub = {"state": "SC", "county": "", "source": "counties_sc.sc_dew_lien_registry",
            "source_url": "walled://counties_sc.sc_dew_lien_registry", "raw": {}}
    assert ewp._skip_from_punchlist(stub) is False


def test_export_drops_both_cases_end_to_end(tmp_path):
    board, ldir, verifiers = _setup(tmp_path)
    rows = list(ROWS.values()) + [
        {"state": "SC", "county": "Spartanburg", "parcel_id": "7155328760", "listing_type": "unknown",
         "source": "counties_sc.spartanburg_condemned",
         "source_url": "https://maps.spartanburgcounty.org/server/rest/services/GIS/CAMA_Parcels/FeatureServer/0",
         "raw": {"distressed": True}},
        {"state": "SC", "county": "", "listing_type": "unknown",
         "source": "counties_sc.spartanburg_condemned",
         "source_url": "walled://counties_sc.spartanburg_condemned", "raw": {}},
    ]
    with gzip.open(board, "wt", encoding="utf-8") as f:
        json.dump(rows, f)
    s, items, out = _run(tmp_path, board, ldir, verifiers)
    assert not any(it.get("source") == "counties_sc.spartanburg_condemned" for it in items)
    assert s["board_rows"] == len(rows)


def test_source_attested_sources_recognized():
    """2026-12-21 wall-audit rule: the producer is the government's own record and the claim
    is a point-in-time fact that cannot become untrue -- confirmed by reading each source's own
    code (see the `_SOURCE_ATTESTED_SOURCES` table's own comment for the per-source reasoning)."""
    for src in ewp._SOURCE_ATTESTED_SOURCES:
        assert ewp._is_source_attested({"source": src}) is True
    assert ewp._is_source_attested({"source": "counties_generic.state_contamination.nc_dam_safety"})
    assert not ewp._is_source_attested({"source": "counties_nc.transylvania_vacant"})  # a status claim
    assert not ewp._is_source_attested({"source": ""})


def test_source_attested_row_dropped_from_uncovered_but_not_from_a_real_signal_item(tmp_path):
    """A source-attested row with NO verifier applying is dropped entirely (needs no re-check).
    One that a real verifier DOES cover must still get that real item -- the skip only
    swallows the synthetic 'uncovered' placeholder, never a genuine classify() finding."""
    board, ldir, verifiers = _setup(tmp_path)
    dam_wall = _mod("fake_dam_wall", "env_wall",
                    lambda r: r.get("source") == "counties_generic.state_contamination.nc_dam_safety",
                    wall=True)
    attested_uncovered = {"state": "NC", "county": "Transylvania", "parcel_id": "T1",
                          "listing_type": "unknown", "source": "counties_nc.nc_ecourts_estates",
                          "source_url": "https://example.test/estates/T1", "raw": {}}
    attested_and_walled = {"state": "NC", "county": "Testco", "parcel_id": "9999999999",
                           "listing_type": "unknown", "source": "counties_generic.state_contamination.nc_dam_safety",
                           "source_url": "https://example.test/dam/1", "raw": {}}
    rows = list(ROWS.values()) + [attested_uncovered, attested_and_walled]
    with gzip.open(board, "wt", encoding="utf-8") as f:
        json.dump(rows, f)
    s, items, out = _run(tmp_path, board, ldir, verifiers + [dam_wall])
    assert not any(it.get("source") == "counties_nc.nc_ecourts_estates" for it in items)
    assert any(it.get("source") == "counties_generic.state_contamination.nc_dam_safety" for it in items)
    assert s["board_rows"] == len(rows)
