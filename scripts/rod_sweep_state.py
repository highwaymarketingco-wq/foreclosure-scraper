"""State for scripts/backfill_rod_lien_priority_sweep.py that stops it spinning on the same
unproductive county forever. The real bug this fixes: the sweep's auto-pick always takes the
highest-eligible-remaining county, but a truncated row never gets a lien_priority stamp, so a
county whose candidates are mostly truncated never drops out of "eligible" -- the auto-pick
re-selects it every single invocation, hammering that county's host for zero new rows each
time (SC Sumter, 2026-12-21/22: 84 of 94 candidates truncated, the same 84 re-attempted every
pass, 0 stamped for over an hour).

Two independent mechanisms:
  * `truncated_rows` -- a row whose lookup came back truncated gets a dated marker here and is
    excluded from candidates() from then on. Not a board stamp, not credit -- the row still has
    no raw['lien_priority'], and a future truncated-retry pass (paging through the vendor's own
    result grid, not built yet) is expected to read this file, retry exactly these rows, and
    clear their markers on success.
  * `county_cooldown` -- a county whose last real pass stamped zero NEW rows (every remaining
    candidate was truncated, no-owner, walled, capped or erroring) is benched for 24h so the
    auto-pick moves on to a county that can actually make progress. --county still overrides
    this explicitly; only the auto-pick respects it. Each entry carries a label (default
    "zero progress"; 2026-12-22 added "host unreachable" for 3+ consecutive connection errors
    in one county -- see record_host_unreachable and process_county's own consecutive-error
    counter, added after NC Stanly burned ~20 minutes retrying a dead host one row at a time).

Same mkdir-lock, read-modify-write shape as scripts/rod_wall_state.py -- not reused directly
since the two scripts track different things (one lookup counter + wall events per platform
family, this one truncated rows + zero-progress counties per sweep target), but small enough
that sharing would cost more clarity than it saved.
"""
from __future__ import annotations

import json
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

COOLDOWN_H = 24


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
                raise TimeoutError("rod_sweep_state: lock held too long")
            time.sleep(0.2)
    try:
        yield
    finally:
        lock_dir.rmdir()


def _load(state_path: Path) -> dict:
    if not state_path.exists():
        return {"truncated_rows": {}, "county_cooldown": {}, "county_cooldown_labels": {}}
    state = json.loads(state_path.read_text())
    state.setdefault("county_cooldown_labels", {})
    return state


def _save(state_path: Path, state: dict) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, indent=2, sort_keys=True))


def truncated_keys(state_path: Path) -> set[str]:
    """Dedupe keys to exclude from candidates() -- already marked truncated, not yet retried."""
    with _locked(state_path):
        state = _load(state_path)
    return set(state["truncated_rows"])


def record_truncated(state_path: Path, keys: list[str]) -> None:
    if not keys:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    with _locked(state_path):
        state = _load(state_path)
        for k in keys:
            state["truncated_rows"][k] = now_iso
        _save(state_path, state)


def clear_truncated(state_path: Path, keys: list[str]) -> None:
    """For the future truncated-retry pass: drop these rows' markers once resolved."""
    with _locked(state_path):
        state = _load(state_path)
        for k in keys:
            state["truncated_rows"].pop(k, None)
        _save(state_path, state)


def cooled_down_counties(state_path: Path) -> dict[tuple[str, str], str]:
    """(state, county) -> label for every currently-benched county. A plain `in`/`not in`
    membership test against the return value works exactly as it did when this returned a
    bare set (dict membership checks keys), so existing callers need no change; new callers
    can also read the label via cooled[(state, county)]."""
    now_iso = datetime.now(timezone.utc).isoformat()
    with _locked(state_path):
        state = _load(state_path)
        state["county_cooldown"] = {k: v for k, v in state["county_cooldown"].items()
                                     if v > now_iso}
        state["county_cooldown_labels"] = {k: v for k, v in state["county_cooldown_labels"].items()
                                            if k in state["county_cooldown"]}
        _save(state_path, state)
    out: dict[tuple[str, str], str] = {}
    for k in state["county_cooldown"]:
        st, _, co = k.partition(":")
        out[(st, co)] = state["county_cooldown_labels"].get(k, "zero progress")
    return out


def record_zero_progress(state_path: Path, state_abbr: str, county: str,
                          label: str = "zero progress") -> None:
    until_iso = (datetime.now(timezone.utc) + timedelta(hours=COOLDOWN_H)).isoformat()
    key = f"{state_abbr}:{county}"
    with _locked(state_path):
        state = _load(state_path)
        state["county_cooldown"][key] = until_iso
        state["county_cooldown_labels"][key] = label
        _save(state_path, state)


def record_host_unreachable(state_path: Path, state_abbr: str, county: str) -> None:
    """3+ consecutive connection errors for one county (process_county's own counter) ends
    that county's pass immediately -- this benches it the same 24h as a zero-progress pass,
    labeled distinctly so --list and a report show the real cause instead of "zero progress"."""
    record_zero_progress(state_path, state_abbr, county, label="host unreachable")


def clear_county_cooldown(state_path: Path, state_abbr: str, county: str) -> None:
    key = f"{state_abbr}:{county}"
    with _locked(state_path):
        state = _load(state_path)
        state["county_cooldown"].pop(key, None)
        state["county_cooldown_labels"].pop(key, None)
        _save(state_path, state)
