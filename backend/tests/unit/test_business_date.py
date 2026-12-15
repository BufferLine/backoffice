"""Business dates follow Singapore time, whatever zone the server runs in.

Regression: GitHub's runners are UTC, so between 16:00 and 24:00 UTC (00:00-08:00
SGT) date.today() was a day behind the dates journal entries were posted with, and
the trial balance "as of today" left out the day's entries.
"""
import re
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

import app.business_date as bd
from app.services import ledger


class _FrozenClock(datetime):
    instant = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(bd, "datetime", _FrozenClock)
    return _FrozenClock


def test_business_date_is_singapore_date_when_utc_is_still_yesterday(frozen):
    frozen.instant = datetime(2026, 12, 15, 18, 0, tzinfo=timezone.utc)  # 02:00 SGT on the 16th
    assert bd.today_local() == date(2026, 12, 16)


def test_business_month_turns_over_at_singapore_midnight(frozen):
    frozen.instant = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)  # 00:30 SGT, 1 Dec
    assert bd.current_period() == "2026-12"
    frozen.instant = datetime(2026, 11, 30, 15, 59, tzinfo=timezone.utc)  # 23:59 SGT, 30 Nov
    assert bd.current_period() == "2026-11"


def test_ledger_reexports_the_same_helper():
    assert ledger.today_local is bd.today_local


APP = Path(__file__).resolve().parents[2] / "app"
SERVER_CLOCK = re.compile(r"\bdate\.today\(\)|\bdatetime\.(utcnow|today)\(\)|\bdatetime\.now\(\)")


def test_app_code_never_uses_the_server_zone_for_dates():
    """Use business_date.today_local()/current_period() for dates, datetime.now(timezone.utc) for instants."""
    offenders = [
        f"{path.relative_to(APP.parent)}:{n}: {line.strip()}"
        for path in APP.rglob("*.py")
        for n, line in enumerate(path.read_text().splitlines(), 1)
        if SERVER_CLOCK.search(line)
    ]
    assert offenders == []
