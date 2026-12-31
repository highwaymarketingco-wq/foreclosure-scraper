import importlib.util
from pathlib import Path

from foreclosure_scraper import parcel_cache

spec = importlib.util.spec_from_file_location(
    "rpc", Path(__file__).resolve().parents[1] / "scripts" / "refresh_parcel_cache.py")
rpc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rpc)


def test_weekly_job_includes_statewide_layer_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(parcel_cache, "CACHE_DIR", tmp_path)
    for n in ("cabarrus.sqlite", "rutherford.sqlite", "cabarrus.roll.sqlite", "nonsense.sqlite"):
        (tmp_path / n).touch()
    assert rpc.onemap_cached() == ["Cabarrus"]
    assert ("Cabarrus", None) in rpc.targets([])
    assert rpc.targets(["Lee:SC"]) == [("Lee", "SC")]


def test_dual_state_nc_caches_are_refreshed(tmp_path, monkeypatch):
    monkeypatch.setattr(parcel_cache, "CACHE_DIR", tmp_path)
    (tmp_path / "lee_nc.sqlite").touch()
    (tmp_path / "beaufort_sc.sqlite").touch()      # SC half: SC_DUAL_LAYERS covers it
    (tmp_path / "anson.sqlite").write_bytes(b"x")  # built before Anson needed a state
    (tmp_path / "union.sqlite").touch()            # empty leftover, not a cache
    assert rpc.onemap_cached() == ["Anson", "Lee"]
