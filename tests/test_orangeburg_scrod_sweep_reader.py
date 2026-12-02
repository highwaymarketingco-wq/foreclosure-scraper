"""Tests for CS.OrangeburgScrodReader -- the enrichment_county_lien_sweep.py registration that
checks EXISTING board rows' owner names against Orangeburg's legacy SCROD register (a different
job from scrapers/counties_sc/orangeburg_scrod.py's own OrangeburgSCROD, which creates brand-new
standalone Listings from the same two tables).

Row fixtures are the same structurally-faithful, live-confirmed-shape copies
tests/test_orangeburg_scrod.py already uses (not re-derived here).
"""
from __future__ import annotations

from datetime import date

from foreclosure_scraper import enrichment_county_lien_sweep as ES
from foreclosure_scraper.rod import county_sweeps as CS

_FEDERAL_HTML = """
<tr>
<td valign="top" align="center"><input type="radio" name="detail" onClick="javascript:submitSearch(this,'DetailIndex.asp?Table=FederalLiens&Instrument=2024000082&FileDate=11/4/2024')"></td>
<td valign="top" align="center"><input type="checkbox" name="selectInstrument" id="selectInstrument" value="2024000082"></td>
<td valign="top" align="center"><font class="Data">&nbsp;</font></td>
<td align="Left" ><font class="Data">

<font color="#800000">HAPPYLAND AFTER SCHOOL CLUBHOUSE INC </font>
<br>
1167 HENLEY ST                &nbsp;&nbsp;&nbsp;                              <br />
ORANGEBURG SC 29115                     <br />
Tax:2663.60   <br>

<br>
Desc:                                                                           &nbsp;&nbsp;&nbsp;Instrument #:2024000082
<br>

Discharge Date:2/4/2025&nbsp;&nbsp;&nbsp;Discharge Type1
</font></td>
<td valign="top" align="Left"><font class="Data">11/4/2024</font></td>
<td valign="top" align="Left"><font class="Data">&nbsp;</font></td>
<td valign="top" align="center">&nbsp;</td>
</tr>
<tr>
<td valign="top" align="center"><input type="radio" name="detail" onClick="javascript:submitSearch(this,'DetailIndex.asp?Table=FederalLiens&Instrument=2026000024&FileDate=9/15/2026')"></td>
<td valign="top" align="center"><input type="checkbox" name="selectInstrument" id="selectInstrument" value="2026000024"></td>
<td valign="top" align="center"><font class="Data">&nbsp;</font></td>
<td align="Left" ><font class="Data">

<font color="#800000">ROBINSON WYONDA </font>
<br>
4469 CLEVELAND ST                                                          <br />
Tax:1200.00   <br>
</font></td>
<td valign="top" align="Left"><font class="Data">9/15/2026</font></td>
<td valign="top" align="Left"><font class="Data">&nbsp;</font></td>
<td valign="top" align="center">&nbsp;</td>
</tr>
"""

_MECH_HTML = """
<tr>
<td valign="top" align="center"><input type="radio" name="detail" onClick="javascript:submitSearch(this,'DetailIndex.asp?Table=MechLiens&Instrument=2026000018&FileDate=3/10/2026')"></td>
<td valign="top" align="center"><input type="checkbox" name="selectInstrument" id="selectInstrument" value="2026000018"></td>
<td valign="top" align="center"><font class="Data">J</font></td>
<td align="Left" ><font class="Data">

<font color="#800000">ORANGEBURG REDI MIX CONCRETE INC </font>&nbsp;|&nbsp;HEXAGON SERVICE GROUP LLC THE
<br>
Book:02014&nbsp;&nbsp;&nbsp;Page:00008&nbsp;&nbsp;&nbsp;Instrument #:2026000018
<br>
</font></td>
<td valign="top" align="Left"><font class="Data">3/10/2026</font></td>
<td valign="top" align="Left"><font class="Data">MECH LIEN  </font></td>
<td valign="top" align="center">&nbsp;</td>
</tr>
<tr>
<td valign="top" align="center"><input type="radio" name="detail" onClick="javascript:submitSearch(this,'DetailIndex.asp?Table=MechLiens&Instrument=2026000018&FileDate=3/10/2026')"></td>
<td valign="top" align="center"><input type="checkbox" name="selectInstrument" id="selectInstrument" value="2026000018"></td>
<td valign="top" align="center"><font class="Data">K</font></td>
<td align="Left" ><font class="Data">

<font color="#800000">HEXAGON SERVICE GROUP LLC THE </font>&nbsp;|&nbsp;ORANGEBURG REDI MIX CONCRETE INC
<br>
Book:02014&nbsp;&nbsp;&nbsp;Page:00008&nbsp;&nbsp;&nbsp;Instrument #:2026000018
<br>
</font></td>
<td valign="top" align="Left"><font class="Data">3/10/2026</font></td>
<td valign="top" align="Left"><font class="Data">MECH LIEN  </font></td>
<td valign="top" align="center">&nbsp;</td>
</tr>
<tr>
<td valign="top" align="center"><input type="radio" name="detail" onClick="javascript:submitSearch(this,'DetailIndex.asp?Table=MechLiens&Instrument=2025000007&FileDate=3/10/2025')"></td>
<td valign="top" align="center"><input type="checkbox" name="selectInstrument" id="selectInstrument" value="2025000007"></td>
<td valign="top" align="center"><font class="Data">J</font></td>
<td align="Left" ><font class="Data">

<font color="#800000">MARTIN MARIETTA MATERIALS INC </font>&nbsp;|&nbsp;SUPER LAND HOLDINGS LLC
<br>
Book:02014&nbsp;&nbsp;&nbsp;Page:00008&nbsp;&nbsp;&nbsp;Instrument #:2025000007
<br>
</font></td>
<td valign="top" align="Left"><font class="Data">3/10/2025</font></td>
<td valign="top" align="Left"><font class="Data">MECH REL  </font></td>
<td valign="top" align="center">&nbsp;</td>
</tr>
"""

_LOGIN_OK = "<html>welcome.asp <a href='Logout1.asp'>Logout</a></html>"


class FakeResp:
    def __init__(self, text: str, status_code: int = 200, url: str = "https://orangeburgscrod.org/welcome.asp") -> None:
        self.text, self.status_code, self.url = text, status_code, url


class FakeClient:
    """Stands in for httpx.Client: .get()/.post() keyed by exact URL suffix, no real network."""

    def __init__(self, table_html: dict[str, str], login_ok: bool = True) -> None:
        self.table_html = table_html
        self.login_ok = login_ok
        self.calls: list[tuple[str, str]] = []

    def get(self, url, **kw):
        self.calls.append(("GET", url))
        if "InstrumentsIndex.asp" in url:
            table = kw["params"]["Table"]
            return FakeResp(self.table_html.get(table, ""))
        return FakeResp("<html>home</html>")

    def post(self, url, **kw):
        self.calls.append(("POST", url))
        return FakeResp(_LOGIN_OK if self.login_ok else "<html>bad login</html>", url=url)

    def close(self) -> None:
        pass


def _reader(table_html, login_ok=True):
    rd = CS.OrangeburgScrodReader("Orangeburg", client=FakeClient(table_html, login_ok))
    return rd


def test_open_requires_credential_files(tmp_path, monkeypatch):
    rd = _reader({})
    monkeypatch.setattr(rd.OB, "_SECRETS", tmp_path / "nonexistent")
    import pytest
    with pytest.raises(RuntimeError, match="missing credentials"):
        rd.open()


def test_open_raises_on_failed_login(tmp_path, monkeypatch):
    (tmp_path / "username.txt").write_text("u")
    (tmp_path / "password.txt").write_text("p")
    rd = _reader({}, login_ok=False)
    monkeypatch.setattr(rd.OB, "_SECRETS", tmp_path)
    import pytest
    with pytest.raises(RuntimeError, match="login failed"):
        rd.open()


def test_open_succeeds_with_real_credentials_and_posts_the_login_form(tmp_path, monkeypatch):
    (tmp_path / "username.txt").write_text("realuser")
    (tmp_path / "password.txt").write_text("realpass")
    rd = _reader({})
    monkeypatch.setattr(rd.OB, "_SECRETS", tmp_path)
    rd.open()
    assert ("POST", "https://orangeburgscrod.org/LoginAction.asp") in rd.client.calls


def test_read_parses_both_tables_skips_discharged_and_released_dedupes_mech_pair():
    rd = _reader({"FederalLiens": _FEDERAL_HTML, "MechLiens": _MECH_HTML})
    recs, overflow = rd.read(date(2024, 1, 1), date(2026, 12, 1))
    assert overflow is False
    # FederalLiens: HAPPYLAND has a Discharge Date -> dropped; ROBINSON WYONDA stays.
    fed = [r for r in recs if r["i"] == "2026000024"]
    assert len(fed) == 1 and fed[0]["fs"] == ["ROBINSON WYONDA"] and fed[0]["d"] == "2026-09-15"
    assert not any(r["i"] == "2024000082" for r in recs)          # discharged, dropped
    # MechLiens: the J/K pair for 2026000018 collapses to ONE row (both parties kept via fs);
    # the MECH REL row (2025000007) is dropped as a release, not an active lien.
    mech = [r for r in recs if r["i"] == "2026000018"]
    assert len(mech) == 1
    assert set(mech[0]["fs"]) == {"ORANGEBURG REDI MIX CONCRETE INC", "HEXAGON SERVICE GROUP LLC THE"}
    assert mech[0]["t"] == "MECH LIEN"
    assert not any(r["i"] == "2025000007" for r in recs)          # MECH REL, dropped


def test_read_sends_the_mmddyyyy_date_window_to_both_tables():
    client = FakeClient({"FederalLiens": "", "MechLiens": ""})
    rd = CS.OrangeburgScrodReader("Orangeburg", client=client)
    rd.read(date(2024, 6, 1), date(2024, 6, 30))
    get_calls = [c for c in client.calls if c[0] == "GET" and "InstrumentsIndex.asp" in c[1]]
    assert len(get_calls) == 2  # FederalLiens + MechLiens


def test_party_index_finds_a_federal_lien_owner_by_name():
    rd = _reader({"FederalLiens": _FEDERAL_HTML, "MechLiens": ""})
    recs, _ = rd.read(date(2024, 1, 1), date(2026, 12, 1))
    idx = CS.PartyIndex()
    for rec in recs:
        idx.add(rec)
    hits = idx.match("ROBINSON WYONDA")
    assert hits and hits[0]["fit"] == "exact" and hits[0]["i"] == "2026000024"


def test_registered_in_sweep_counties_and_credited_by_gap_matrix():
    assert ("SC", "Orangeburg") in ES.SWEEP_COUNTIES
    jobs = ES.SWEEP_COUNTIES[("SC", "Orangeburg")]
    assert [j.kind for j in jobs] == ["lien"]
    assert isinstance(jobs[0].factory(), CS.OrangeburgScrodReader)

    import importlib
    import sys

    sys.path.insert(0, "scripts")
    try:
        gm = importlib.import_module("gap_matrix")
        importlib.reload(gm)
        assert ("SC", "Orangeburg") in gm._county_lien_sweep_lien_credit()
    finally:
        sys.path.remove("scripts")
