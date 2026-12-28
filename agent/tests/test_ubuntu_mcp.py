from unittest.mock import AsyncMock, MagicMock, patch

from clanker_on_call.monitoring.checks.health import UbuntuMcpProbe
from clanker_on_call.monitoring.checks.runner import Status, run_check
from clanker_on_call.services.vm import UbuntuMcpClient


def test_mcp_check_only_initializes():
    probe = UbuntuMcpProbe(UbuntuMcpClient("http://example.invalid", "test"))
    session = AsyncMock()
    transport = MagicMock()
    transport.__aenter__.return_value = ()
    with patch("clanker_on_call.services.vm.streamable_http_client", return_value=transport), \
            patch("clanker_on_call.services.vm.ClientSession") as client:
        client.return_value.__aenter__.return_value = session
        assert run_check(probe).status == Status.OK
        session.initialize.assert_awaited_once()
        session.initialize.side_effect = TimeoutError("private detail")
        result = run_check(probe)
        assert result.status == Status.UNKNOWN
        assert "private detail" not in result.summary
        session.call_tool.assert_not_called()
