"""http_client.post_text(impersonate=True): added 2026-12-22 for Cleveland NC's classic-ASP
SearchService.asp (rod/county_sweeps.py) -- a SharedSession held two separate cookie jars (one
httpx.AsyncClient, one curl_cffi AsyncSession), so a plain-httpx POST never saw a Set-Cookie an
earlier impersonated GET on the same `session` received. impersonate=True posts through the SAME
curl_cffi tier so cookies carry over. No real network: curl_cffi.requests.AsyncSession is faked."""
from __future__ import annotations

import asyncio

import httpx
import pytest

from foreclosure_scraper import http_client as H

URL = "https://example.invalid/SearchService.asp?cmd=search"


class _FakeResp:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text


class _FakeCurlSession:
    """Mimics curl_cffi.requests.AsyncSession enough for post_text(impersonate=True): a
    cookies dict a prior get() could have populated, and a scripted post() response queue."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.cookies: dict = {}

    async def post(self, url, headers=None, data=None, impersonate=None, timeout=None,
                    proxies=None, allow_redirects=None):
        self.calls += 1
        item = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(item, Exception):
            raise item
        return _FakeResp(item)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def test_impersonate_true_reuses_the_sessions_own_curl_client(monkeypatch):
    """The whole point of impersonate=True: it posts through session.curl_session(), the SAME
    curl_cffi client an earlier get_text(impersonate=True, session=session) call would have used
    -- not a fresh, cookie-less AsyncSession per call."""
    fake = _FakeCurlSession([200])
    fake.cookies["ASPSESSIONID"] = "ALREADY-SET-BY-AN-EARLIER-GET"

    session = H.SharedSession()

    async def fake_curl_session():
        return fake

    monkeypatch.setattr(session, "curl_session", fake_curl_session)

    text = asyncio.run(H.post_text(URL, impersonate=True, session=session))
    assert text == ""
    assert fake.calls == 1


def test_impersonate_true_retries_a_transient_code_then_succeeds(monkeypatch):
    fake = _FakeCurlSession([503, 503, 200])
    session = H.SharedSession()

    async def fake_curl_session():
        return fake

    monkeypatch.setattr(session, "curl_session", fake_curl_session)
    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    text = asyncio.run(H.post_text(URL, impersonate=True, session=session))
    assert text == ""
    assert fake.calls == 3


def test_impersonate_true_raises_once_on_a_4xx_without_retrying(monkeypatch):
    """Mirrors get_text's own '4xx is asked once' rule (audit 2026-10-09,
    _retryable_get_error) -- a client error like Cleveland's 400 session_expired is not
    worth three identical, doomed attempts."""
    fake = _FakeCurlSession([400, 200])  # a 200 waits on call 2, which must never happen
    session = H.SharedSession()

    async def fake_curl_session():
        return fake

    monkeypatch.setattr(session, "curl_session", fake_curl_session)

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(H.post_text(URL, impersonate=True, session=session))
    assert fake.calls == 1


def test_impersonate_true_without_a_session_opens_its_own(monkeypatch):
    """session=None (the default) must still work: impersonate=True's fallback path opens
    its own curl_cffi AsyncSession per call, same shape get_text's impersonate tier already
    has for the no-session case."""
    fake = _FakeCurlSession([200])

    class _Module:
        AsyncSession = staticmethod(lambda: fake)

    monkeypatch.setattr("curl_cffi.requests.AsyncSession", lambda: fake)

    text = asyncio.run(H.post_text(URL, impersonate=True))
    assert text == ""
    assert fake.calls == 1


async def _no_sleep(_seconds):
    return None
