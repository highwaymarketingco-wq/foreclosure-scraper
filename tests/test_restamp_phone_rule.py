"""R21: a call-ready block on a number the phone rule now rejects is picked up (2026-12-30)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import restamp_after_read_fixes as R  # noqa: E402


def _rec(tier, phone_link, why="agent_contact"):
    return {"raw": {"call_ready": {"tier": tier, "phone": phone_link},
                    "owner_phone": {"phone": "8035550100", "role": "agent", "source": "liensnc_agent"}}}


def test_only_callable_blocks_with_a_stale_phone_link_are_picked(monkeypatch):
    monkeypatch.setattr(R, "phone_fact", lambda rec: {"link": "not_owner"})
    assert R.phone_rule_changed(_rec("A", "tied"))
    assert R.phone_rule_changed(_rec("C", "name_match_only"))
    assert not R.phone_rule_changed(_rec("C", "not_owner"))
    assert not R.phone_rule_changed(_rec("D", "tied"))
    monkeypatch.setattr(R, "phone_fact", lambda rec: {"link": "tied"})
    assert not R.phone_rule_changed(_rec("A", "tied"))
