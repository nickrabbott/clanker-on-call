import json
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

import pytest

from clanker_on_call.services.errors import ServiceError, ServiceTimeoutError
from clanker_on_call.services.http import open_response


def test_default_http_error_only_exposes_status():
    request = Request("http://device.invalid/lineup.json")
    body = BytesIO(b"private")
    error = HTTPError(request.full_url, 403, "private", {"Server": "private"}, body)
    with patch("urllib.request.urlopen", side_effect=error):
        with pytest.raises(ServiceError, match="^HDHomeRun HTTP 403 Forbidden$") as exc:
            with open_response(request, "HDHomeRun"):
                pytest.fail("HTTP errors must not yield a response")
    assert exc.value.details == {"status_code": 403}
    assert body.closed


def test_timeout_during_read_closes_response():
    request = Request("http://device.invalid/lineup.json")
    with patch("urllib.request.urlopen") as urlopen:
        stream = urlopen.return_value
        stream.__enter__.return_value.read.side_effect = TimeoutError()
        with pytest.raises(ServiceTimeoutError, match="HDHomeRun request timed out"):
            with open_response(request, "HDHomeRun", timeout=5) as response:
                json.load(response)
        urlopen.assert_called_once_with(request, timeout=5)
        stream.__exit__.assert_called_once()
