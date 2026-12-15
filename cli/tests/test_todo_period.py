"""acct todo list defaults to the books' month (Singapore time), not the operator's clock."""
from datetime import datetime, timezone
from unittest.mock import patch

from acct.commands import todo
from acct.main import app


class _Clock(datetime):
    instant = datetime(2026, 11, 30, 16, 30, tzinfo=timezone.utc)  # 00:30 SGT on 1 Dec

    @classmethod
    def now(cls, tz=None):
        return cls.instant.astimezone(tz) if tz else cls.instant.replace(tzinfo=None)


def test_default_period_is_the_singapore_month(runner):
    with patch.object(todo, "datetime", _Clock), patch.object(todo, "api_get", return_value={"items": []}) as get:
        result = runner.invoke(app, ["todo", "list"])
    assert result.exit_code == 0, result.output
    assert get.call_args.kwargs["params"]["period"] == "2026-12"
