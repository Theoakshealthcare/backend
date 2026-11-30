"""The one place the care-plan code reads the clock.

Every timestamp in this schema is naive UTC, and "today" means the HOME_TIMEZONE (Africa/Lagos) date. Reading
``datetime.utcnow()`` and ``local_today()`` separately, in many modules, lets a test pin one and not the other, and a run that
crosses Lagos midnight (23:00-24:00 UTC) then disagrees with itself: a row stamped by the real clock lands on a different
Lagos day than the date the test pinned.

So the care-plan services, and the care-plan model column defaults, call ``utcnow()`` / ``local_today()`` here. A test
replaces ``_source`` once (``monkeypatch.setattr(clock, "_source", lambda: instant)``, see ``app/tests/clock_helpers.py``)
and every consumer follows, including a module that did ``from app.core.clock import utcnow``, because ``utcnow`` looks the
source up at call time. Production behaviour is unchanged: the source is the real clock.
"""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from app.core.config import settings


def _real_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


_source = _real_utcnow


def utcnow() -> datetime:
    """Now as naive UTC (the schema's convention)."""
    return _source()


def to_local_date(moment: datetime) -> date:
    """A naive-UTC timestamp as a date in HOME_TIMEZONE."""
    return moment.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.HOME_TIMEZONE)).date()


def local_today() -> date:
    """Today's date in HOME_TIMEZONE, from the same instant ``utcnow()`` reports."""
    return to_local_date(utcnow())
