"""Proves owner_compare.py's independent_fields_for() and owner_agrees() cannot be
fooled by the raw.owner_name_source stamp the blank-owner_name patch (queue item 2,
2026-12-23) writes. Not under tests/ -- owner_compare.py (same directory) is not wired
into any pipeline, so pytest collecting it would be noise, not coverage. Run with:
.venv/bin/python3 scripts/one_off/test_owner_compare_ignores_stamp.py from the repo root.
"""
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from owner_compare import independent_fields_for, owner_agrees, _GENERIC_PIPELINE_BLOCKS  # noqa: E402

FAILS = []


def check(name, cond):
    status = "PASS" if cond else "FAIL"
    print(f"[{status}] {name}")
    if not cond:
        FAILS.append(name)


# 1) owner_name_source is in the generic pipeline-block skip set this module already
# carries (same list has_independent_identity_fixed uses) -- a direct, structural check.
check("owner_name_source listed in _GENERIC_PIPELINE_BLOCKS",
      "owner_name_source" in _GENERIC_PIPELINE_BLOCKS)

# 2) For every mapped registry source, stamping owner_name_source (and leaving the
# source's OWN named block empty, as it would be on these excluded rows) must still
# return (None, None) -- the stamp must never be picked up as this source's
# independent evidence.
for source in ["counties_nc.nc_deq_dsca", "counties_generic.epa_frs.sems",
               "counties_generic.epa_frs.acres",
               "counties_generic.state_contamination.nc_inactive_hazardous"]:
    raw = {"owner_name_source": {"source": "parcel lookup", "matched_field": "Record_Number",
                                  "date": "2026-12-23"}}
    owner, addr = independent_fields_for(source, raw)
    check(f"independent_fields_for({source}) ignores the stamp -> (None, None)",
          owner is None and addr is None)

# 3) Even if a caller mistakenly fed the stamped owner_name itself in as the
# "independent" side of a comparison, owner_agrees must not short-circuit to True
# just because both sides happen to be the same string written by the same patch --
# this checks the comparison function doesn't special-case anything about this shape,
# it just compares two strings like any other pair (sanity: equal strings DO agree,
# which is correct and unrelated to the stamp -- the real protection is item 2 above,
# which stops the stamped name from ever being read in as the "independent" side at all).
check("owner_agrees is a plain string comparison, no special-casing for this shape",
      owner_agrees("SMITH, JOHN", "SMITH, JOHN") is True
      and owner_agrees("SMITH, JOHN", "JONES, MARY") is False)

print()
if FAILS:
    print(f"{len(FAILS)} FAILED: {FAILS}")
    sys.exit(1)
print("ALL PASSED")
