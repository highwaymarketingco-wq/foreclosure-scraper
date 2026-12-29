"""scripts/ledger_two_way_sync.py: what each side would gain is decided by content, a settled
pair gains nothing in either direction, and a newer answer is never replaced by an older one."""
import copy
import importlib.util
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from foreclosure_scraper.verification import core
from foreclosure_scraper.verification import ledger as L

_p = Path(__file__).resolve().parent.parent / "scripts" / "ledger_two_way_sync.py"
_spec = importlib.util.spec_from_file_location("ledger_two_way_sync", _p)
sync = importlib.util.module_from_spec(_spec); sys.modules["ledger_two_way_sync"] = sync
_spec.loader.exec_module(sync)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def _row(n):
    return {"state": "NC", "county": "Buncombe", "parcel_id": f"8772959699{n:05d}",
            "street_address": f"{n} Turner Cove Rd", "listing_type": "tax_lien", "owner_name": "DOE JANE"}


def _rec(led, n, verdict, days):
    at = T0 + timedelta(days=days)
    led.record(_row(n), core.result("tax_lien", verdict, {}, source="s", version="v1",
                                    verifier="tax_lien_buncombe", now=at), ttl_days=30, now=at)


def test_each_side_gains_only_what_it_lacks_and_then_nothing():
    mac, vm = L.Ledger("tax_lien"), L.Ledger("tax_lien")
    _rec(mac, 1, "confirmed", 0); _rec(mac, 2, "confirmed", 0)      # row 2: the Mac's copy is older
    _rec(vm, 2, "refuted", 5); _rec(vm, 3, "confirmed", 1)          # row 3: only the VM has it
    gained, back = sync.merge_gain(mac, copy.deepcopy(vm))
    assert (gained, back) == (2, 0) and len(mac.rows) == 3
    assert {e["latest"]["verdict"] for e in mac.rows.values()} == {"confirmed", "refuted"}
    gained, back = sync.merge_gain(vm, copy.deepcopy(mac))          # the VM lacked row 1, and the
    assert (gained, back) == (2, 0) and len(vm.rows) == 3           # Mac's older answer on row 2 (history)
    assert sync.merge_gain(mac, copy.deepcopy(vm)) == (0, 0)        # settled: a round writes nothing
    assert sync.merge_gain(vm, copy.deepcopy(mac)) == (0, 0)


def test_the_newer_answer_survives_from_either_side():
    mac, vm = L.Ledger("tax_lien"), L.Ledger("tax_lien")
    _rec(mac, 1, "refuted", 9); _rec(vm, 1, "confirmed", 2)
    assert sync.merge_gain(mac, copy.deepcopy(vm))[1] == 0          # the Mac's newer answer stays
    (e,) = mac.rows.values()
    assert e["latest"]["verdict"] == "refuted"
    sync.merge_gain(vm, copy.deepcopy(mac))
    (e,) = vm.rows.values()
    assert e["latest"]["verdict"] == "refuted"


def test_went_back_is_an_older_answer_the_ledgers_rule_does_not_prefer():
    old = {"checked_at": "2026-12-10T00:00:00Z", "verdict": "unconfirmed", "verifier": "v", "verifier_version": "1"}
    dec = {"checked_at": "2026-12-01T00:00:00Z", "verdict": "confirmed", "verifier": "v", "verifier_version": "1"}
    assert not sync.went_back(old, dec)                       # the rule's own older-wins case
    assert sync.went_back(dict(dec, checked_at="2026-12-20T00:00:00Z"), dec)      # decisive, older: a step back
    assert not sync.went_back(dec, dict(dec, checked_at="2026-12-20T00:00:00Z"))  # newer: never


def test_push_copies_every_new_module_the_copied_stage_module_needs():
    """2026-12-29: sc_tax_stage gained an import the VM checkout did not have, and every
    Mac -> VM merge failed. A module it imports at top level must be pushed and preloaded."""
    import ast
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    tree = ast.parse((root / "src/foreclosure_scraper/sc_tax_stage.py").read_text())
    needs = {n.module for n in tree.body
             if isinstance(n, ast.ImportFrom) and n.level == 1 and "." not in n.module}
    push = (root / "scripts/ledger_two_way_sync.py").read_text()
    merge = (root / "scripts/vm_ledger_merge_incoming.py").read_text()
    order = re.search(r"for _name in \(([^)]*)\)", merge).group(1)
    for name in needs:
        assert f'"{name}_mac.py"' in push, name
        assert order.index(f'"{name}"') < order.index('"sc_tax_stage"'), name
