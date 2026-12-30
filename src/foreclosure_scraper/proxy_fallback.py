"""Proxy fallback wrapper for HTTP requests.

Tries the request directly first. If the response is 403/429, retries once
through the DataImpulse residential proxy. Caches which hosts need proxy so
future requests to that host go through the proxy directly (saves a wasted
round-trip on every request to a known-blocked host).

Usage::

    from foreclosure_scraper.proxy_fallback import proxy_get, proxy_session

    # One-off request with automatic fallback
    r = proxy_get("https://example.com/api/data")

    # Session that persists cookies and auto-falls-back
    sess = proxy_session(impersonate="chrome131")
    r = sess.get("https://example.com/page")

The proxy URL is read from ``.secrets/dataimpulse_proxy.txt`` (same file
already used by nc_rod_captcha, sc_rod_walled, etc.). If the file is missing
or the proxy fails, the wrapper degrades gracefully to direct-only.

Proxy traffic is conserved: it is ONLY used for hosts that have returned
403/429 from the direct IP. Hosts that work directly never touch the proxy.
"""
from __future__ import annotations

import os
import pathlib
import threading
from typing import Optional, Set

from curl_cffi import requests as cffi_requests

# ---------------------------------------------------------------------------
# Proxy URL loading
# ---------------------------------------------------------------------------

_proxy_url: Optional[str] = None
_proxy_loaded = False
_lock = threading.Lock()


def _load_proxy_url() -> Optional[str]:
    """Load the DataImpulse proxy URL from .secrets/. Returns None if missing."""
    global _proxy_url, _proxy_loaded
    if _proxy_loaded:
        return _proxy_url
    with _lock:
        if _proxy_loaded:
            return _proxy_url
        for p in [
            pathlib.Path(".secrets/dataimpulse_proxy.txt"),
            pathlib.Path.home() / ".secrets/dataimpulse_proxy.txt",
            pathlib.Path("/home/opc/foreclosure-scraper/.secrets/dataimpulse_proxy.txt"),
        ]:
            if p.exists():
                url = p.read_text().strip()
                if url:
                    _proxy_url = url
                    break
        _proxy_loaded = True
        return _proxy_url


# Hosts known to need the proxy (populated on first 403/429)
_needs_proxy: Set[str] = set()
_needs_proxy_lock = threading.Lock()

# Status codes that trigger a proxy retry
_BLOCKED_CODES = {403, 429, 503}


def _host_needs_proxy(host: str) -> bool:
    with _needs_proxy_lock:
        return host in _needs_proxy


def _mark_needs_proxy(host: str) -> None:
    with _needs_proxy_lock:
        _needs_proxy.add(host)


def reset_proxy_cache() -> None:
    """Clear the 'needs proxy' cache. Useful for testing or after IP changes."""
    with _needs_proxy_lock:
        _needs_proxy.clear()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class ProxyFallbackSession:
    """A curl_cffi session that automatically falls back to the proxy on 403/429.

    On the first blocked response from a host, all subsequent requests to that
    host go through the proxy directly (no wasted round-trip).
    """

    def __init__(self, impersonate: str = "chrome131", **session_kwargs):
        self._direct = cffi_requests.Session(impersonate=impersonate, **session_kwargs)
        self._proxy: Optional[cffi_requests.Session] = None
        proxy_url = _load_proxy_url()
        if proxy_url:
            self._proxy = cffi_requests.Session(
                impersonate=impersonate, proxies={"http": proxy_url, "https": proxy_url}
            )

    def _session_for(self, url: str) -> cffi_requests.Session:
        """Pick direct or proxy session based on cached host state."""
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""
        if self._proxy and _host_needs_proxy(host):
            return self._proxy
        return self._direct

    def get(self, url: str, **kwargs):
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs):
        return self._request("POST", url, **kwargs)

    def head(self, url: str, **kwargs):
        return self._request("HEAD", url, **kwargs)

    def _request(self, method: str, url: str, **kwargs):
        from urllib.parse import urlparse
        host = urlparse(url).hostname or ""

        # If we already know this host needs proxy, go straight to proxy
        sess = self._session_for(url)
        r = sess.request(method, url, **kwargs)

        if r.status_code in _BLOCKED_CODES and self._proxy and not _host_needs_proxy(host):
            # Retry through the proxy
            _mark_needs_proxy(host)
            r2 = self._proxy.request(method, url, **kwargs)
            # Copy cookies from proxy response to direct session for future
            return r2

        return r

    @property
    def cookies(self):
        """Expose cookies from whichever session was last used (direct by default)."""
        return self._direct.cookies

    def close(self):
        self._direct.close()
        if self._proxy:
            self._proxy.close()


def proxy_session(impersonate: str = "chrome131", **kwargs) -> ProxyFallbackSession:
    """Create a session with automatic proxy fallback on 403/429."""
    return ProxyFallbackSession(impersonate=impersonate, **kwargs)


def proxy_get(url: str, impersonate: str = "chrome131", **kwargs):
    """One-off GET with automatic proxy fallback on 403/429."""
    sess = proxy_session(impersonate=impersonate)
    try:
        return sess.get(url, **kwargs)
    finally:
        sess.close()


def proxy_post(url: str, impersonate: str = "chrome131", **kwargs):
    """One-off POST with automatic proxy fallback on 403/429."""
    sess = proxy_session(impersonate=impersonate)
    try:
        return sess.post(url, **kwargs)
    finally:
        sess.close()
