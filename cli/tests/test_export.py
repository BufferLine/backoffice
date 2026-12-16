"""acct export download asks the backend's real endpoint and reads the key it returns."""
from unittest.mock import MagicMock, patch

from acct.commands import export
from acct.main import app


def test_download_uses_the_download_endpoint(runner, tmp_path):
    response = MagicMock()
    response.read.return_value = b"zip bytes"
    stream = MagicMock()
    stream.__enter__.return_value = response
    with patch.object(export, "api_get", return_value={"download_url": "https://files.example/x.zip"}) as get, \
         patch("httpx.stream", return_value=stream) as http:
        result = runner.invoke(app, ["export", "download", "abc", "--output", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert get.call_args.args[0] == "/api/exports/abc/download"
    assert http.call_args.args == ("GET", "https://files.example/x.zip")
    response.raise_for_status.assert_called_once()
    assert (tmp_path / "export-abc.zip").read_bytes() == b"zip bytes"
