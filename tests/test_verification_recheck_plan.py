"""The recheck tool hands the sweep a plan whose priority ends with the tier rank."""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
_spec = importlib.util.spec_from_file_location("vrecheck", ROOT / "scripts" / "verification_recheck.py")
vr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vr)


def test_plan_priority_ends_with_a_tier_rank_the_sweep_can_print():
    found = {"tax_lien": {"k1": ((2, 91234), {"street_address": "1 A St"}, "v"),      # COLD, board order 91,234
                          "k2": ((3, 5), {}, "v")}}                                  # no tier
    plan = vr.build_plan(found)
    for prio, _key, _row, _v in plan["tax_lien"]:
        assert ("HOT", "WARM", "COLD", "-")[int(prio[-1])]                # the sweep's own lookup
    assert [p[0][-1] for p in plan["tax_lien"]] == [2, 3]
