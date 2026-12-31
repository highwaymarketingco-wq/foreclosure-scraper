"""Greenville's PublicSearch host refused us (HTTP 403, 2026-12-31): nothing may ask it again."""
import pytest

from foreclosure_scraper import enrichment_generic_rod as generic
from foreclosure_scraper.rod import publicsearch as ps
from foreclosure_scraper.rod import sc_polite

HOST = ps.PUBLICSEARCH_COUNTIES[("SC", "greenville")]["host"]


class NoNetwork:
    """A requests-like session that fails the test if anything is sent."""

    def request(self, *a, **kw):
        raise AssertionError(f"a request was sent: {a}")


@pytest.fixture(autouse=True)
def _clean():
    sc_polite.reset_walled()
    yield
    sc_polite.reset_walled()


def test_greenville_is_not_an_enabled_register():
    assert ("SC", "Greenville") not in generic.ROD_CONFIG
    assert ("SC", "Oconee") in generic.ROD_CONFIG


def test_the_session_refuses_the_host_without_sending():
    session = sc_polite.PoliteSession(session=NoNetwork())
    with pytest.raises(sc_polite.RodWalled, match="resting"):
        session.get(f"https://{HOST}/")
    assert session.requests == 0


def test_a_chain_lookup_reports_walled_without_sending():
    sock = ps._Socket(HOST, session=sc_polite.PoliteSession(session=NoNetwork()),
                      connect=lambda *a, **kw: pytest.fail("a socket was opened"))
    out = ps.chain("Greenville", "THISTLEDOWN AMOS K", socket=sock)
    assert out["status"] == "walled"
    assert "resting" in sc_polite.walled_reason("SC", "Greenville")


def test_oconee_is_not_rested():
    assert ps.PUBLICSEARCH_COUNTIES[("SC", "oconee")]["host"] not in sc_polite.RESTED_HOSTS
