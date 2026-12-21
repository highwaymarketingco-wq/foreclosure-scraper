"""enrich_gis_attrs() on rows whose raw, or raw['gis'], is null (VM3 TypeError, 2026-12-21)."""
import asyncio

import pytest

from foreclosure_scraper import enrichment_gis_attrs as ga
from foreclosure_scraper.models import Listing


@pytest.mark.parametrize("raw", [None, {"gis": None}])
def test_null_raw_or_null_gis_is_stamped_not_crashed(monkeypatch, raw):
    async def no_feature(*a, **k):
        return None

    monkeypatch.setattr(ga, "_resolve_layer", lambda li: "http://layer.invalid")
    monkeypatch.setattr(ga, "_query_point", no_feature)
    monkeypatch.setattr(ga, "_query_parcel", no_feature)
    monkeypatch.setattr(ga, "_load_cache", lambda: None)
    monkeypatch.setattr(ga, "_save_cache", lambda: None, raising=False)
    monkeypatch.setattr(ga, "_ATTR_CACHE", {})
    monkeypatch.setenv("FORECLOSURE_CACHE_JOIN", "0")
    li = Listing.model_construct(source="t", source_url="http://x", state="NC", county="Gaston",
                                 parcel_id=None, latitude=35.26, longitude=-81.18, raw=raw)

    stats = asyncio.run(ga.enrich_gis_attrs([li]))

    assert stats["queried"] == 1
    assert li.raw["gis"]["queried"] is True
