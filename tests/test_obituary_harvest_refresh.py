"""obituary_harvest_refresh.py: a daily-refresh loop body that grows ObituaryStore from the 3
in-scope plain-HTTP harvesters (gannett_obituaries, funeral_home_rss, obituary_feeds) and saves
it -- no board I/O. Covers: one dead harvester doesn't stop the others, and the store is saved
exactly once with the combined total."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import pytest

import obituary_harvest_refresh as mod


class _FakeStore:
    def __init__(self):
        self.records = []
        self.saved = 0

    def __len__(self):
        return len(self.records)

    def load(self):
        return self

    def save(self):
        self.saved += 1


class _FakeScraper:
    def __init__(self, rows=None, raises=None):
        self._rows = rows or []
        self._raises = raises

    async def fetch(self):
        if self._raises:
            raise self._raises
        return self._rows


@pytest.mark.asyncio
async def test_one_dead_harvester_does_not_stop_the_others(monkeypatch):
    store = _FakeStore()
    monkeypatch.setattr(mod, "ObituaryStore", lambda: store)
    monkeypatch.setattr(mod, "harvest_records", lambda rows, st: len(rows))

    ok_rows = ["r1", "r2"]
    classes = [
        lambda: _FakeScraper(raises=RuntimeError("host down")),
        lambda: _FakeScraper(rows=ok_rows),
    ]
    monkeypatch.setattr(mod, "HARVESTERS", classes)

    rc = await mod.run()

    assert rc == 0
    assert store.saved == 1  # saved once, even though one harvester raised


@pytest.mark.asyncio
async def test_store_saved_once_with_combined_total(monkeypatch):
    store = _FakeStore()
    monkeypatch.setattr(mod, "ObituaryStore", lambda: store)

    added_calls = []

    def fake_harvest(rows, st):
        added_calls.append(len(rows))
        return len(rows)

    monkeypatch.setattr(mod, "harvest_records", fake_harvest)
    classes = [
        lambda: _FakeScraper(rows=["a", "b"]),
        lambda: _FakeScraper(rows=["c"]),
        lambda: _FakeScraper(rows=[]),
    ]
    monkeypatch.setattr(mod, "HARVESTERS", classes)

    rc = await mod.run()

    assert rc == 0
    assert added_calls == [2, 1, 0]
    assert store.saved == 1
