"""Pin the care-plan clock in a test (see ``app.core.clock``).

The service, the care-plan model defaults and ``factories.make_booking`` all read one clock, so a test that pins it sees one
instant everywhere. The default instant sits just after Lagos midnight (23:30 UTC on the 25th is 00:30 on the 26th), so UTC
date != Lagos date and any test that quietly mixes the two fails every time, not once a day in CI's midnight window.

``OAKLY_TEST_NOW`` (naive UTC, ISO format, for example ``2026-11-25T12:00:00``) replaces the instant, to prove a test file holds
at any time of day without waiting for it.
"""

import os
from datetime import datetime

from app.core import clock

PINNED_NOW = datetime.fromisoformat(os.environ.get("OAKLY_TEST_NOW", "2026-11-25T23:30:00")).replace(tzinfo=None)
PINNED_TODAY = clock.to_local_date(PINNED_NOW)  # the Lagos date of PINNED_NOW


def pin_clock(monkeypatch, instant: datetime = PINNED_NOW) -> datetime:
    """Make ``clock.utcnow()`` and ``clock.local_today()`` report ``instant`` (naive UTC) for this test."""
    monkeypatch.setattr(clock, "_source", lambda: instant)
    return instant
