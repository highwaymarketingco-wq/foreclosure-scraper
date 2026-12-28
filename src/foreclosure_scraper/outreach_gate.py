"""Owner decision 2026-12-27: no automatic text messages and no call openers until the board is
finished. Letters and mailing data are unaffected, and nothing already stored is cleared.

Set OUTREACH_TEXTS_AND_OPENERS=1 to turn generation back on.
"""
from __future__ import annotations

import os

ENV_VAR = "OUTREACH_TEXTS_AND_OPENERS"


def texts_and_openers_enabled() -> bool:
    return os.environ.get(ENV_VAR, "").strip() == "1"
