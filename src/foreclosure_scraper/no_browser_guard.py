"""NO_BROWSER_NO_SOLVER=1: browser and CAPTCHA-solver paths raise instead of running.

Installed from the package __init__, so every script, main.py and child Python process that
imports foreclosure_scraper honours it. Three layers: blocked imports (browser libraries and
this repo's solver modules), explicit checks in the shared browser helpers, and an audit hook
that refuses to start a browser binary or resolve a solver host.

Every refusal is recorded against the source that was running (current_source), because many
callers swallow the error and return fewer rows. A source with a recorded refusal did not run
completely and must not age its prior rows (run_coverage.py).
"""
from __future__ import annotations

import contextvars
import importlib.abc
import os
import sys

ENV = "NO_BROWSER_NO_SOLVER"

BLOCKED_LIBS = (
    "playwright", "patchright", "rebrowser_playwright", "camoufox", "nodriver", "zendriver",
    "selenium", "seleniumbase", "undetected_chromedriver", "pyppeteer", "DrissionPage",
    "botasaurus", "scrapling.fetchers", "faster_whisper", "twocaptcha", "capsolver", "ddddocr",
)
BLOCKED_OWN = tuple("foreclosure_scraper." + m for m in (
    "enrichment_2captcha", "enrichment_capsolver", "enrichment_recaptcha_audio",
    "enrichment_recaptcha_v3", "enrichment_recaptcha_visual_claude", "enrichment_waf_oss",
    "tyler_waf_token", "tyler_session_capture", "math_captcha", "_vendor.awswaf",
))
BROWSER_BINARIES = ("chrome", "chromium", "firefox", "headless_shell", "camoufox", "msedge",
                    "google chrome", "xvfb")
SOLVER_HOSTS = ("2captcha.com", "capsolver.com", "anti-captcha.com", "capmonster.cloud")

current_source: contextvars.ContextVar[str] = contextvars.ContextVar("current_source", default="")
blocked_sources: set[str] = set()
_installed = False


class BrowserOrSolverBlocked(ImportError):
    """An ImportError, so optional-import fallbacks skip the path instead of crashing the run."""


def active() -> bool:
    return os.environ.get(ENV) == "1"


def check(what: str) -> None:
    """Raise if the guard is on. For browser helpers that are not reached through an import."""
    if active():
        blocked_sources.add(current_source.get())
        raise BrowserOrSolverBlocked(f"{what} refused: {ENV}=1")


def _blocked_name(name: str) -> bool:
    return any(name == b or name.startswith(b + ".") for b in BLOCKED_LIBS + BLOCKED_OWN)


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if _blocked_name(name):
            check(f"import {name}")
        return None


def _audit(event: str, args: tuple) -> None:
    if event in ("subprocess.Popen", "os.posix_spawn", "os.exec"):
        exe = os.path.basename(str(args[0] or "")).lower()
        if not exe and len(args) > 1 and args[1]:
            exe = os.path.basename(str(args[1][0])).lower()
        if exe.startswith(BROWSER_BINARIES):
            check(f"start {exe}")
    elif event == "os.system":
        cmd = str(args[0]).lower()
        if any(b in cmd for b in BROWSER_BINARIES):
            check("os.system browser")
    elif event == "socket.getaddrinfo":
        host = args[0].decode() if isinstance(args[0], bytes) else str(args[0])
        if host.lower().endswith(SOLVER_HOSTS):
            check(f"connect to {host}")


def install() -> None:
    global _installed
    if _installed or not active():
        return
    loaded = sorted(m for m in sys.modules if _blocked_name(m))
    if loaded:
        raise RuntimeError(f"{ENV}=1 set too late, already imported: {loaded[:5]}")
    sys.meta_path.insert(0, _Finder())
    sys.addaudithook(_audit)
    _installed = True
