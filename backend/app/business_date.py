"""The company's business date and month.

The books are kept in Singapore time, but servers (and CI runners) usually run in
UTC. `date.today` uses the server's zone, so between 00:00 and 08:00 SGT it
returns yesterday: entries posted "today" then fell outside a trial balance "as
of today", and month-based defaults pointed at last month on the 1st. Use these
helpers for every business date; a unit test rejects date.today and naive datetime.now in app code.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("Asia/Singapore")


def today_local() -> date:
    return datetime.now(LOCAL_TZ).date()


def current_period() -> str:
    """The current business month as YYYY-MM."""
    return today_local().strftime("%Y-%m")
