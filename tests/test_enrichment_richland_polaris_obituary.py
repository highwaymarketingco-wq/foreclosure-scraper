"""enrichment_richland_polaris_obituary.py: pure parsing against a real captured response
(2026-12-03, tests/fixtures/richland_polaris_obituary_*.html) plus the name-fit gate, exercised
against synthetic rows so the full/given_surname/death-signal cases are each unambiguous. See
that module's docstring for the live site shape (two plain GETs sharing a session cookie, no
VIEWSTATE round-trip -- NOT the WebForms-postback dead end this looked like at a glance)."""
from __future__ import annotations

from pathlib import Path

from foreclosure_scraper import enrichment_richland_polaris_obituary as m
from foreclosure_scraper.models import Listing

FIXTURES = Path(__file__).parent / "fixtures"


def test_parses_real_feagins_result():
    """Real citations for the surname 'Feagins' (live-captured 2026-12-03): 3 bare
    single-word 'Feagins' entries (no given name -- obit_person() in _best_fit will reject
    these as unparseable, by design) and 2 married/maiden entries 'Scott, Juanita Feagins'."""
    html = (FIXTURES / "richland_polaris_obituary_feagins.html").read_text()
    total, rows = m._parse_results(html)
    assert total == 5
    assert len(rows) == 5
    assert rows[0] == {"name": "Feagins", "publication": "The State", "published": "1957-09-12",
                       "cn": "338693", "detail_url":
                           "https://rlcpro2.richlandlibrary.com/polaris/search/title.aspx"
                           "?ctx=1.1033.0.0.1&pos=1&cn=338693"}
    assert rows[3]["name"] == "Scott, Juanita Feagins"
    assert rows[3]["publication"] == "The State"
    assert rows[3]["published"] == "2012-09-01"


def test_parses_no_results_as_empty():
    html = (FIXTURES / "richland_polaris_obituary_noresults.html").read_text()
    assert m._parse_results(html) == (0, [])


def test_eligible_requires_sc_richland_with_owner_name():
    good = Listing.model_construct(state="SC", county="Richland", owner_name="FEAGINS SAUNDRA",
                                   raw={})
    assert m._eligible(good)

    wrong_state = Listing.model_construct(state="NC", county="Richland",
                                          owner_name="FEAGINS SAUNDRA", raw={})
    assert not m._eligible(wrong_state)

    wrong_county = Listing.model_construct(state="SC", county="Horry",
                                           owner_name="FEAGINS SAUNDRA", raw={})
    assert not m._eligible(wrong_county)

    no_owner = Listing.model_construct(state="SC", county="Richland", owner_name="", raw={})
    assert not m._eligible(no_owner)

    already_done = Listing.model_construct(
        state="SC", county="Richland", owner_name="FEAGINS SAUNDRA",
        raw={m.SRC_KEY: {"surname": "Feagins", "total_hits": 0}})
    assert not m._eligible(already_done)


def test_best_fit_full_match_needs_no_death_signal():
    li = Listing.model_construct(state="SC", county="Richland", owner_name="FEAGINS SAUNDRA J",
                                 raw={})
    rows = [{"name": "Feagins, Saundra J", "publication": "The State", "published": "1999-01-01",
            "cn": "1", "detail_url": "https://example/1"}]
    fit = m._best_fit(li, rows)
    assert fit is not None
    assert fit["level"] == "full"


def test_best_fit_rejects_given_surname_without_a_death_signal():
    """A common given+surname pair with no middle name on either side, and nothing else on the
    roll saying the owner died, must NOT be treated as a confident match -- the same
    conservative policy enrichment_obituary_match.py applies to every other obituary source."""
    li = Listing.model_construct(state="SC", county="Richland", owner_name="FEAGINS SAUNDRA",
                                 raw={})
    rows = [{"name": "Feagins, Saundra", "publication": "The State", "published": "1999-01-01",
            "cn": "1", "detail_url": "https://example/1"}]
    assert m._best_fit(li, rows) is None


def test_best_fit_accepts_given_surname_when_roll_already_signals_death():
    li = Listing.model_construct(state="SC", county="Richland",
                                 owner_name="HEIRS OF FEAGINS SAUNDRA", raw={})
    rows = [{"name": "Feagins, Saundra", "publication": "The State", "published": "1999-01-01",
            "cn": "1", "detail_url": "https://example/1"}]
    fit = m._best_fit(li, rows)
    assert fit is not None
    assert fit["level"] == "given_surname"


def test_best_fit_rejects_a_different_person_sharing_the_surname():
    """'Scott, Juanita Feagins' (a married woman's maiden-name citation) must not attach to a
    board owner named Saundra Feagins -- different given name, not the same person."""
    li = Listing.model_construct(state="SC", county="Richland", owner_name="FEAGINS SAUNDRA",
                                 raw={})
    html = (FIXTURES / "richland_polaris_obituary_feagins.html").read_text()
    _, rows = m._parse_results(html)
    assert m._best_fit(li, rows) is None


class _FakeSession:
    def __init__(self, html: str):
        self._html = html

    def get(self, *a, **k):
        return _FakeResp(self._html)


class _FakeResp:
    def __init__(self, text: str):
        self.text = text

    def raise_for_status(self):
        pass


_SYNTHETIC_HIT = """
<div class="c-results-utility-result-count"> 1 - 1 of 1 </div>
<div class="search__position">
  <div class="nsm-brief-primary-title-group">
    <a href="https://rlcpro2.richlandlibrary.com/polaris/search/title.aspx?ctx=1&amp;pos=1&amp;cn=42">
      <span class="nsm-short-item">Feagins, Saundra J</span>
    </a>
  </div>
  <span class="nsm-brief-label nsm-e102">Publication: </span><span class="x">The State 1/2/1999</span>
</div>
"""


def test_enrich_writes_citation_only_obituary_block_on_a_confident_match():
    li = Listing.model_construct(state="SC", county="Richland", owner_name="FEAGINS SAUNDRA J",
                                 raw={})
    stats = m.enrich_richland_polaris_obituary([li], session=_FakeSession(_SYNTHETIC_HIT))
    assert stats == {"eligible": 1, "searched": 1, "matched": 1, "search_errors": 0}
    assert li.raw[m.SRC_KEY]["surname"] == "FEAGINS"
    ob = li.raw[m.RAW_KEY]
    assert ob["decedent"] == "Feagins, Saundra J"
    assert ob["citation_only"] is True
    assert ob["published"] == "1999-01-02"
    assert ob["publication"] == "The State"
    assert ob["county"] == "Richland"
    assert ob["state"] == "SC"
    assert "death_date" not in ob
    assert ob["name_fit"]["level"] == "full"


def test_enrich_respects_max_rows():
    rows = [Listing.model_construct(state="SC", county="Richland",
                                    owner_name=f"FEAGINS SAUNDRA{i}", raw={}) for i in range(5)]
    stats = m.enrich_richland_polaris_obituary(rows, session=_FakeSession(_SYNTHETIC_HIT),
                                               max_rows=2)
    assert stats["searched"] == 2
    assert stats["eligible"] == 3  # the loop still counts eligibility before the max_rows cutoff,
                                   # same shape as enrichment_watauga_tax_search.py's own test
