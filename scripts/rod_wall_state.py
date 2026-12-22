"""Per-family, per-county safety state for scripts/backfill_rod_generic_boardwide.py --
the owner's 2026-12-21 conditions on top of the raw['rod'] production backfill: a county
that walls is benched for 24h and logged; 3 walled counties for one family in a rolling 24h
window pauses that whole family; a running real-lookup counter per family gates a hand-check
at 500 and a hard stop before 5000 so nobody runs this unsupervised past that line.

One JSON file, read-modify-written under a plain mkdir lock (board_lock is for the board
itself, not this). Small and single-purpose on purpose -- this is safety bookkeeping, not a
general state store.

COUNTY KEYS ARE BARE NAMES, NOT STATE-QUALIFIED. Safe today -- ROD_CONFIG has zero county-name
collisions across NC/SC (checked 2026-12-21) -- but a future county sharing a name with an
existing one across states would wrongly share a bench entry. Flagging rather than fixing: the
families this module serves today (nc_cott_v4/nc_lookup/nc_tyler/nc_cchs_classic) are NC-only.

WALL LABELS. record_walls() takes an optional `label`, defaulting to "walled" -- stored
alongside (not inside) walled_counties so the bench/pause/prune logic never has to care about
its type. Added 2026-12-22 for nc_cchs_classic, whose "wall" turned out to be a client-TLS-
fingerprint 403 on a plain requests session, not a real CAPTCHA/anti-bot block; the caller
passes label="blocked for plain HTTP" for that family so --status shows the real cause.
"""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

WALL_COOLDOWN_H = 24
FAMILY_PAUSE_STRIKES = 3
HANDCHECK_AT = 500
HARD_STOP_AT = 5000


@contextmanager
def _locked(state_path: Path):
    lock_dir = state_path.with_suffix(".lock")
    deadline = time.monotonic() + 60
    while True:
        try:
            lock_dir.mkdir()
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise TimeoutError("rod_wall_state: lock held too long")
            time.sleep(0.2)
    try:
        yield
    finally:
        lock_dir.rmdir()


def _load(state_path: Path) -> dict:
    if not state_path.exists():
        return {"walled_counties": {}, "wall_labels": {}, "family_walls_24h": {},
                "family_paused_until": {}, "lookups_done": {}, "checkpoint": {}}
    state = json.loads(state_path.read_text())
    state.setdefault("wall_labels", {})
    return state


def _save(state_path: Path, state: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True))


def _prune(state: dict, now: datetime) -> None:
    cutoff = (now - timedelta(hours=WALL_COOLDOWN_H)).isoformat()
    state["walled_counties"] = {k: v for k, v in state["walled_counties"].items() if v > cutoff}
    state["wall_labels"] = {k: v for k, v in state["wall_labels"].items()
                             if k in state["walled_counties"]}
    for fam, events in list(state["family_walls_24h"].items()):
        kept = [e for e in events if e > cutoff]
        if kept:
            state["family_walls_24h"][fam] = kept
        else:
            del state["family_walls_24h"][fam]
    for fam, until in list(state["family_paused_until"].items()):
        if until <= now.isoformat():
            del state["family_paused_until"][fam]


def status(state_path: Path, family: str) -> dict:
    """Read-only: counties currently benched, whether the family is paused, lookup counts."""
    now = datetime.now(timezone.utc)
    with _locked(state_path):
        state = _load(state_path)
        _prune(state, now)
        _save(state_path, state)
    benched = {c for c, until in state["walled_counties"].items() if until > now.isoformat()}
    return {
        "benched_counties": benched,
        "benched_labels": {c: state["wall_labels"].get(c, "walled") for c in benched},
        "family_paused_until": state["family_paused_until"].get(family),
        "lookups_done": state["lookups_done"].get(family, 0),
        "checkpoint": state["checkpoint"].get(family),
    }


def record_walls(state_path: Path, family: str, counties: list[str],
                  label: str = "walled") -> dict:
    """Record one or more counties that walled this pass. `label` is stored per county for
    --status to show (default "walled"; pass e.g. "blocked for plain HTTP" when the real
    cause is not a genuine anti-bot wall -- see the module docstring). Returns whether this
    pass's walls pushed the family over FAMILY_PAUSE_STRIKES in the last 24h."""
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    until_iso = (now + timedelta(hours=WALL_COOLDOWN_H)).isoformat()
    with _locked(state_path):
        state = _load(state_path)
        _prune(state, now)
        for c in counties:
            state["walled_counties"][c] = until_iso
            state["wall_labels"][c] = label
            state["family_walls_24h"].setdefault(family, []).append(now_iso)
        strikes = len(state["family_walls_24h"].get(family, []))
        paused = False
        if strikes >= FAMILY_PAUSE_STRIKES:
            state["family_paused_until"][family] = until_iso
            paused = True
        _save(state_path, state)
    return {"strikes_24h": strikes, "family_paused": paused}


def add_lookups(state_path: Path, family: str, n: int) -> dict:
    """Advance the real-lookup counter; returns which checkpoint (if any) was just crossed."""
    with _locked(state_path):
        state = _load(state_path)
        total = state["lookups_done"].get(family, 0) + n
        state["lookups_done"][family] = total
        crossed = None
        done = state["checkpoint"].get(family)
        if total >= HANDCHECK_AT and done != "handcheck_500" and done != "stop_5000":
            crossed = "handcheck_500"
            state["checkpoint"][family] = "handcheck_500"
        if total >= HARD_STOP_AT and done != "stop_5000":
            crossed = "stop_5000"
            state["checkpoint"][family] = "stop_5000"
        _save(state_path, state)
    return {"total": total, "crossed": crossed}
