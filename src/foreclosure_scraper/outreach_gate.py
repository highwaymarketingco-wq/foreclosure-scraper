"""Owner decision 2026-12-27: no automatic text messages and no call openers until the board is
finished. Mailing data is unaffected. No letter, e-mail or text drafts are generated at all, and
stored ones are cleared by scripts/clear_outreach_drafts.py.

Set OUTREACH_TEXTS_AND_OPENERS=1 to turn generation back on.
"""
from __future__ import annotations

import os

ENV_VAR = "OUTREACH_TEXTS_AND_OPENERS"


def texts_and_openers_enabled() -> bool:
    return os.environ.get(ENV_VAR, "").strip() == "1"
