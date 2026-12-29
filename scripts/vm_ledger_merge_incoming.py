"""VM side of the two-way verification-ledger sync: merge a copy of the Mac's ledger INTO this
machine's ledger, for the signals named. Copied to the VM's home by scripts/ledger_two_way_sync.py
and run there; it changes nothing in the checkout but the ledger files.

    python vm_ledger_merge_incoming.py <repo> <incoming dir> --signals a,b [--apply] [--lock-wait S]

The incoming copies are read first. Then the lock every ledger writer on the machine takes
(logs/.verification_sweep.lock) is taken ONCE for all signals, waiting up to --lock-wait
seconds for a running sweep to end; under it each signal's local copy is read fresh, merged
(Ledger.merge_from: the newer answer wins, whichever side holds it) and saved under the board
lock. If the lock does not come free in time nothing is merged this round. A merge that would replace any latest answer with an older one is not saved. Without
--apply nothing is written. One line of JSON per signal, then a TOTAL line.

A file `ledger_mac.py` beside this script, when present, is used as the ledger module for the
merge (VM1's own copy has the slow merge_from; rules and file format are the same).
"""
import fcntl, json, signal as _sig, sys, time, types
from pathlib import Path

repo, inc = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
arg = lambda name, default=None: sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
apply, signals = "--apply" in sys.argv, [s for s in (arg("--signals", "") or "").split(",") if s]
lock_wait = int(arg("--lock-wait", "2400"))
sys.path.insert(0, str(repo / "src"))
_here = Path(sys.argv[0]).resolve().parent
# ledger_mac.py imports names from sc_tax_stage that an older VM checkout does not have, so the
# Mac's copy of that module is loaded first, the same way.
# sc_tax_stage in turn imports sc_county_sale_results (2026-12-29), so that one is loaded first.
for _name in ("sc_county_sale_results", "sc_tax_stage"):
    _copy = _here / f"{_name}_mac.py"
    if not _copy.is_file():
        continue
    import foreclosure_scraper.verification  # noqa: F401
    _sn = f"foreclosure_scraper.{_name}"
    _sreal = repo / "src" / "foreclosure_scraper" / f"{_name}.py"
    _sm = types.ModuleType(_sn); _sm.__file__ = str(_sreal); _sm.__package__ = "foreclosure_scraper"
    sys.modules[_sn] = _sm
    exec(compile(_copy.read_text(), str(_sreal), "exec"), _sm.__dict__)
_alt = _here / "ledger_mac.py"
if _alt.is_file():
    import foreclosure_scraper.verification  # noqa: F401
    _n = "foreclosure_scraper.verification.ledger"
    _real = repo / "src" / "foreclosure_scraper" / "verification" / "ledger.py"
    _m = types.ModuleType(_n); _m.__file__ = str(_real); _m.__package__ = "foreclosure_scraper.verification"
    sys.modules[_n] = _m
    exec(compile(_alt.read_text(), str(_real), "exec"), _m.__dict__)
from foreclosure_scraper.verification import ledger as _L  # noqa: E402
from foreclosure_scraper.verification.ledger import Ledger  # noqa: E402
from foreclosure_scraper.web_artifact import board_lock  # noqa: E402

here = repo / "docs" / "handoff" / "verification"
at = lambda e: str((e.get("latest") or {}).get("checked_at") or "")


class _Timeout(Exception):
    pass


def _alarm(*_):
    raise _Timeout()


lockf = open(repo / "logs" / ".verification_sweep.lock", "a+")
total = {"merged": 0, "added": 0, "went_back": 0, "lock_busy": 0, "unreadable": 0}
incoming = {}
for s in signals:
    theirs = Ledger.load(s, inc, strict=False)
    if theirs.problems:
        total["unreadable"] += 1
        print(json.dumps({"signal": s, "skipped": "incoming copy unreadable"}), flush=True)
    else:
        incoming[s] = theirs
held = False
try:
    if apply and incoming:
        _sig.signal(_sig.SIGALRM, _alarm); _sig.alarm(lock_wait)
        try:
            fcntl.flock(lockf.fileno(), fcntl.LOCK_EX); held = True
        except _Timeout:
            total["lock_busy"] = len(incoming)
            for s in incoming:
                print(json.dumps({"signal": s, "skipped": f"run lock busy for {lock_wait}s"}), flush=True)
            incoming = {}
        finally:
            _sig.alarm(0)
    t_lock = time.time()
    for s, theirs in incoming.items():
        out = {"signal": s, "incoming": len(theirs.rows)}
        mine = Ledger.load(s, here, strict=False)
        if mine.problems:
            out["skipped"] = "local copy unreadable"; total["unreadable"] += 1
            print(json.dumps(out), flush=True); continue
        before = {k: dict(e.get("latest") or {}) for k, e in mine.rows.items()}
        mine.merge_from(theirs)
        # an older answer replacing a newer one, unless it is the ledger's own rule (a verifier's
        # earlier decisive answer over its own later "could not tell", same version)
        back = sum(1 for k, old in before.items() if k in mine.rows
                   and at(mine.rows[k]) < str(old.get("checked_at") or "")
                   and not _L.taken_back(mine.rows[k], old)   # a retraction, not a step back
                   and not _L._better(mine.rows[k].get("latest") or {}, old))
        out.update(before=len(before), after=len(mine.rows), went_back=back)
        total["went_back"] += back; total["added"] += len(mine.rows) - len(before)
        if back:
            out["skipped"] = "a latest answer would go back: not saved"
        elif apply:
            with board_lock(repo, owner=f"ledger_two_way_{s}", wait=600):
                mine.save(host="two-way-from-mac")
            out["saved"] = True; total["merged"] += 1
        print(json.dumps(out), flush=True)
    total["lock_held_s"] = round(time.time() - t_lock, 1) if held else 0
finally:
    if held:
        fcntl.flock(lockf.fileno(), fcntl.LOCK_UN)
print("TOTAL", json.dumps(total), "APPLIED" if apply else "DRY RUN", flush=True)
