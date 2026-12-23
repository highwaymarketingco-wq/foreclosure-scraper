"""The VM patch sync decides the absentee flag itself (2026-12-23): a VM's stale flag must not
come back over a corrected one."""
import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("sync_vm_patch_exports", Path(__file__).resolve().parents[1] / "scripts" / "sync_vm_patch_exports.py")
sync = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync)

ROW = {"street_address": "104 RIVERWALK CIRCLE", "city": "West Columbia", "zip_code": "29169", "state": "SC"}


def _om(patches, key="k"):
    return patches[key]["raw"]["owner_mailing"]


def test_a_stale_absentee_flag_from_the_vm_is_recomputed():
    patches = {"k": {"raw": {"owner_mailing": {"mailing": "104 RIVERWALK CIR WEST COLUMBIA SC 29169", "absentee": True, "source": "x"}}}}
    out, changed = sync.recompute_absentee(patches, lambda key: [ROW])
    assert _om(out)["absentee"] is False and _om(out)["source"] == "x" and "absentee_reason" in _om(out)
    assert dict(changed) == {"True -> False": 1}
    assert _om(patches)["absentee"] is True                      # the input is not mutated


def test_a_po_box_or_unusable_mailing_becomes_unknown_and_a_real_other_address_stays_absentee():
    mk = lambda m, flag: {"k": {"raw": {"owner_mailing": {"mailing": m, "absentee": flag}}}}
    assert _om(sync.recompute_absentee(mk("PO BOX 9 WEST COLUMBIA SC 29169", True), lambda k: [ROW])[0])["absentee"] is None
    assert _om(sync.recompute_absentee(mk("WEST COLUMBIA SC 29169", True), lambda k: [ROW])[0])["absentee"] is None
    assert _om(sync.recompute_absentee(mk("77 OAK ST ATLANTA GA 30301", False), lambda k: [ROW])[0])["absentee"] is True


def test_the_blocks_own_situs_wins_and_other_patches_pass_untouched():
    patches = {"a": {"raw": {"owner_mailing": {"situs": "9 ELM ST", "mailing": "9 ELM STREET SHELBY NC 28150", "absentee": True}}},
               "b": {"raw": {"comps": {"n": 3}}}, "c": {"raw": {"owner_mailing": "PO BOX 1 RALEIGH NC"}},
               "d": {"raw": {"owner_mailing": {"owner": "X"}}}}
    out, changed = sync.recompute_absentee(patches, lambda key: [])
    assert _om(out, "a")["absentee"] is False
    assert out["b"] is patches["b"] and out["c"] is patches["c"] and out["d"] is patches["d"]
