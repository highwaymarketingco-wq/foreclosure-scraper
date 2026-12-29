import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import county_layer_statement as C  # noqa: E402


def test_evidence_ignores_vision_year_built_demolition_and_comps():
    assert C.evidence({"raw": {"condition_cama": {"source": "x", "year_built": 1950}, "condition_tier": "major",
                               "demolition_permit": {"count": 1}, "recorded_sales": {"sales": [1]}}}) == set()
    assert C.evidence({"raw": {"condition_cama": {"condition": "poor"}}}) == {"condition"}
    assert C.evidence({"source": "a.gastonia_code_enforcement", "raw": {"county_deed_ref": {"date": "2020-01-01"}}}) \
        == {"code", "sales"}


def test_empty_cell_says_none_found():
    text = C.render({}, {}, {}, None, "2026-12-29")
    assert "| Alamance, NC | 0 | none found | none found | none found |" in text
    assert "| code | 0 of 146 | 0 | 146 |" in text
