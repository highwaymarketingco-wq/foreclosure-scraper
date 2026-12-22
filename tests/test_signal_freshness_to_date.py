from datetime import date, datetime

import pytest

from foreclosure_scraper.signal_freshness import to_date


@pytest.mark.parametrize(
    "value,expected",
    [
        ("2025-12-24", date(2025, 12, 24)),
        ("2025-12-24T17:00:00", date(2025, 12, 24)),
        ("12/24/2025", date(2025, 12, 24)),
        ("12-24-2025", date(2025, 12, 24)),
        ("12/24/25", date(2025, 12, 24)),
        ("December 24, 2025", date(2025, 12, 24)),
        ("August 3,2026", date(2026, 8, 3)),
        ("June 22 2026", date(2026, 6, 22)),
        (date(2025, 12, 24), date(2025, 12, 24)),
        (datetime(2025, 12, 24, 17, 0), date(2025, 12, 24)),
        (None, None),
        ("", None),
        ("not a date", None),
    ],
)
def test_to_date_handles_all_known_board_formats(value, expected):
    assert to_date(value) == expected
