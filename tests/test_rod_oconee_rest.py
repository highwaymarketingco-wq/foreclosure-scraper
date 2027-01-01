"""Oconee's PublicSearch host refused us (HTTP 403, 2027-01-01): nothing may ask it again."""
import pytest

from foreclosure_scraper import enrichment_county_lien_sweep as lien_sweep
from foreclosure_scraper import enrichment_generic_rod as generic
from foreclosure_scraper.rod import doc_images, kofile, sc_chain, sc_polite
from foreclosure_scraper.rod import publicsearch as ps

HOST = "oconee.sc.publicsearch.us"


class NoNetwork:
    def request(self, *a, **kw):
        raise AssertionError(f"a request was sent: {a}")


@pytest.fixture(autouse=True)
def _clean():
    sc_polite.reset_walled()
    sc_chain.clear_cache()
    yield
    sc_polite.reset_walled()


def test_no_register_config_sweep_or_image_path_is_enabled():
    key = ("SC", "Oconee")
    assert key not in generic.ROD_CONFIG
    assert key not in lien_sweep.SWEEP_COUNTIES
    assert key not in doc_images.DOC_IMAGE_COUNTIES


def test_the_polite_session_refuses_the_host_without_sending():
    session = sc_polite.PoliteSession(session=NoNetwork())
    with pytest.raises(sc_polite.RodWalled, match="resting"):
        session.get(f"https://{HOST}/")
    assert session.requests == 0


def test_a_chain_lookup_reports_walled_without_sending():
    sock = ps._Socket(HOST, session=sc_polite.PoliteSession(session=NoNetwork()),
                      connect=lambda *a, **kw: pytest.fail("a socket was opened"))
    assert ps.chain("Oconee", "THISTLEDOWN AMOS K", socket=sock)["status"] == "walled"


@pytest.mark.asyncio
async def test_kofile_reader_sends_nothing(monkeypatch):
    monkeypatch.setattr(kofile, "client", lambda *a, **kw: pytest.fail("an HTTP client was opened"))
    monkeypatch.setattr(kofile.websockets, "connect", lambda *a, **kw: pytest.fail("a socket was opened"))
    assert await kofile.search_by_name("SC", "Oconee", "THISTLEDOWN AMOS K") == []
    assert await kofile.discover_recent_nods("SC", "Oconee") == []
