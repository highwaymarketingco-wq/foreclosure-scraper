"""Shared browser-startup helpers for nodriver (undetected Chrome).

Centralises the browser-executable detection so every call site benefits
from the same fallback chain instead of each one hard-coding a path that
only works on a dev Mac.
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
from typing import Any

__all__ = ["start_browser"]


def _ensure_display() -> None:
    """On Linux without a DISPLAY, start Xvfb so headed Chrome works.

    sc_public_index and other WAF-protected sites require headless=False
    Chrome. On a headless server (no X server), this auto-starts Xvfb.
    """
    if os.name != "posix" or not shutil.which("Xvfb"):
        return
    if os.environ.get("DISPLAY"):
        return
    # Check if Xvfb is already running on :99
    try:
        result = subprocess.run(
            ["pgrep", "-f", "Xvfb :99"],
            capture_output=True, text=True, timeout=2,
        )
        if result.returncode == 0:
            os.environ["DISPLAY"] = ":99"
            return
    except Exception:
        pass
    # Start Xvfb
    try:
        subprocess.Popen(
            ["Xvfb", ":99", "-screen", "0", "1920x1080x24"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        os.environ["DISPLAY"] = ":99"
    except Exception:
        pass


def _find_chrome_binary() -> str | None:
    """Return the first Chrome/Chromium binary that exists on this machine."""
    # Explicit env override always wins.
    env_path = os.environ.get("CHROME_BINARY")
    if env_path and os.path.isfile(env_path):
        return env_path

    candidates = [
        "/snap/bin/chromium",            # Ubuntu snap (VM)
        "/usr/bin/chromium-browser",     # Ubuntu wrapper
        "/usr/bin/google-chrome",
        "/usr/bin/chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",  # macOS
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c

    # PATH lookup.
    for name in ("google-chrome", "google-chrome-stable", "chromium-browser", "chromium"):
        found = shutil.which(name)
        if found:
            return found

    # Last resort: a Playwright-bundled Chromium (e.g. `playwright install chromium`
    # with no system Chrome package) -- found live 2026-11-30 on the Oracle VM, which
    # has no apt/snap/rpm Chrome at all, only this. Glob the revision number since it
    # changes on every `playwright install`.
    for pattern in (
        os.path.expanduser("~/.cache/ms-playwright/chromium-*/chrome-linux/chrome"),
        os.path.expanduser("~/.cache/ms-playwright/chromium_headless_shell-*/chrome-linux/*"),
    ):
        matches = sorted(glob.glob(pattern))
        if matches:
            return matches[-1]

    return None


async def start_browser(headless: bool = True, **extra: Any):
    """Start nodriver with automatic browser-path and sandbox detection.

    Wraps ``nodriver.start()`` so every caller gets the right
    ``browser_executable_path`` and ``sandbox=False`` on Linux/snap without
    having to know those details.

    Parameters
    ----------
    headless : bool
        When True, launch Chrome in headless mode via ``--headless=new``.
    **extra
        Additional keyword arguments forwarded to ``nodriver.start()``.
    """
    from .no_browser_guard import check
    check("browser_utils.start_browser")
    import nodriver as uc

    # On Linux servers, ensure a virtual display for headed Chrome.
    if not headless:
        _ensure_display()

    # Don't use nodriver's headless parameter — older versions pass
    # `--headless` which snap Chromium 155+ rejects ("unknown flag").
    # Instead, pass `--headless=new` as a browser arg, which works on
    # all Chrome/Chromium 109+ (Jan 2023+).
    kwargs: dict[str, Any] = {"headless": False}

    chrome_path = _find_chrome_binary()
    if chrome_path:
        kwargs["browser_executable_path"] = chrome_path

    # On snap Chromium, sandbox doesn't work (no access to kernel namespaces).
    # Detect snap and disable sandbox.  Also disable when running as root.
    is_snap = chrome_path is not None and "snap" in (chrome_path or "")
    is_root = os.geteuid() == 0 if hasattr(os, "geteuid") else False
    if is_snap or is_root:
        kwargs["sandbox"] = False

    # Collect browser_args from caller and add --headless=new if needed.
    browser_args = list(extra.pop("browser_args", []))
    if headless:
        browser_args.append("--headless=new")
    # Found live 2026-11-30 on the Oracle VM's Playwright-bundled Chromium (147.0.7727.0,
    # unusually new): nodriver's own CDP connection step failed outright with "Failed to
    # connect to browser" even though Chrome itself launched fine and DevTools was
    # confirmed listening via a direct launch -- a known breaking change in recent
    # Chrome/Chromium versions requires this flag for the DevTools Protocol connection
    # nodriver relies on. Always-on rather than version-gated since it's a no-op on
    # older Chrome.
    browser_args.append("--remote-allow-origins=*")
    if browser_args:
        kwargs["browser_args"] = browser_args

    kwargs.update(extra)
    return await uc.start(**kwargs)
