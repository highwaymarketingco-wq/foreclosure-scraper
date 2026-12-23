#!/usr/bin/env python3
"""Detached, resumable driver for the Brunswick ROD backfill (scripts/backfill_brunswick_rod.py).

Loop: 2 lookup shards in rounds (no board lock), plus one apply (its own short
with_board_lock.sh hold per 3000-row batch) whenever enough finished lookups are waiting.
Stops on: stop file, expiry (2026-12-28), spend over the cap, nothing left to do, or 3 rounds
with no progress. State: docs/handoff/brunswick_rod_backfill/driver.{pid,log,stop,baseline.json}.
Launch: .venv/bin/python scripts/brunswick_rod_driver.py --detach
Stop:   touch docs/handoff/brunswick_rod_backfill/driver.stop   (or kill $(cat driver.pid))
"""
import json, os, subprocess, sys, time
from datetime import datetime, date
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
D = REPO / "docs/handoff/brunswick_rod_backfill"
PID, STOP, BASE = D / "driver.pid", D / "driver.stop", D / "driver.baseline.json"
EXPIRY = date(2026, 12, 28)
CAP = 3.0
PY = str(REPO / ".venv/bin/python")
S = "scripts/backfill_brunswick_rod.py"


def log(m):
    print(f"{datetime.now().isoformat(timespec='seconds')} {m}", flush=True)


def balance():
    code = ("import asyncio;from foreclosure_scraper.enrichment_2captcha import get_account_balance as g;"
            "print(asyncio.run(g()))")
    r = subprocess.run([PY, "-c", code], cwd=REPO, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(REPO / "src")})
    try:
        return float(r.stdout.strip().splitlines()[-1])
    except Exception:
        return None


def status():
    r = subprocess.run([PY, S, "status"], cwd=REPO, capture_output=True, text=True)
    return json.loads(r.stdout[r.stdout.index("{"):])


def ready_rows():
    r = subprocess.run([PY, S, "apply", "--dry-run"], cwd=REPO, capture_output=True, text=True)
    for l in r.stdout.splitlines():
        if "ready to apply" in l:
            return int(l.split(":")[1].split()[0].replace(",", ""))
    return 0


def main():
    if "--detach" in sys.argv:
        p = subprocess.Popen([PY, str(Path(__file__)), "--run"], cwd=REPO, start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=open(D / "driver.log", "a"),
                             stderr=subprocess.STDOUT)
        print("detached pid", p.pid)
        return 0
    if PID.exists():
        try:
            os.kill(int(PID.read_text()), 0)
            print("driver already running"); return 1
        except OSError:
            pass
    PID.write_text(str(os.getpid()))
    STOP.unlink(missing_ok=True)
    if not BASE.exists():
        BASE.write_text(json.dumps({"balance": balance(), "at": datetime.now().isoformat()}))
    base = json.loads(BASE.read_text())["balance"]
    log(f"driver start pid={os.getpid()} baseline balance={base} cap={CAP}")
    apply_p = None
    stalls = 0
    try:
        while True:
            if STOP.exists(): log("stop file present"); break
            if date.today() >= EXPIRY: log("expired"); break
            b = balance()
            if base is not None and b is not None and base - b >= CAP:
                log(f"spend cap reached ({base - b:.3f})"); break
            st = status()
            pending = st["names"].get("never_tried", 0)
            log(f"status never_tried={pending} ok={st['names'].get('ok')} applied={st['rows_applied']} bal={b}")
            if apply_p is not None and apply_p.poll() is not None:
                log(f"apply exited rc={apply_p.returncode}"); apply_p = None
            if apply_p is None:
                rr = ready_rows()
                # Guard added 2026-12-23: this apply stage wrote 8,475 rows name-only, with no
                # check that an instrument's book/page binds it to the row's own parcel record
                # (the 2026-12-23 parent-session decision moved all of them to rod_candidates).
                # Default off (any would-be apply is refused) until a bound-by-book-and-page
                # check is wired in; opt in only once that check exists, via
                # BRUNSWICK_ROD_BOUND_APPLY=1.
                bound_apply_ok = bool(os.environ.get("BRUNSWICK_ROD_BOUND_APPLY"))
                if (rr >= 1500 or (pending == 0 and rr > 0)) and not bound_apply_ok:
                    log(f"apply stage disabled (unbound name-only write guard, 2026-12-23); "
                        f"{rr} rows ready but not applied")
                elif rr >= 1500 or (pending == 0 and rr > 0):
                    log(f"starting apply for {rr} ready rows")
                    apply_p = subprocess.Popen(
                        [PY, S, "apply", "--batch", "3000", "--max-batches", "1", "--lock-wait", "1800"],
                        cwd=REPO, stdout=open(D / "driver_apply.log", "a"), stderr=subprocess.STDOUT)
                elif pending == 0 and rr == 0:
                    log("nothing left to look up or apply"); break
            if pending:
                a = st["names"]
                before = a.get("ok", 0) + a.get("not_searched", 0)
                ps = [subprocess.Popen(
                    [PY, S, "lookup", "--limit", "400", "--gap", "0.5", "--shard", f"{i}/2",
                     "--max-minutes", "25"],
                    cwd=REPO, stdout=open(D / f"driver_lookup{i}.log", "a"), stderr=subprocess.STDOUT)
                    for i in (0, 1)]
                for p in ps:
                    while p.poll() is None:
                        if STOP.exists(): p.terminate()
                        time.sleep(5)
                after = status()["names"]
                prog = after.get("ok", 0) + after.get("not_searched", 0) - before
                stalls = 0 if prog > 0 else stalls + 1
                if stalls >= 3: log("3 rounds without progress; stopping"); break
            else:
                time.sleep(60)
        if apply_p is not None:
            log("waiting for in-flight apply (one batch)")
            try: apply_p.wait(timeout=1900)
            except Exception: pass
    finally:
        PID.unlink(missing_ok=True)
        log("driver exit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
