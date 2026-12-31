import pytest

from clanker_on_call.incidents.models import Incident
from clanker_on_call.monitoring.checks.runner import Result, Status
from clanker_on_call import settings_file
from tests.fakes.tools import FakeJellyfinHealthTool


@pytest.fixture(autouse=True)
def no_settings_file(monkeypatch):
    """Never let an operator's CLANKER_CONFIG leak into tests. Tests opt in explicitly."""
    monkeypatch.delenv("CLANKER_CONFIG", raising=False)
    settings_file._load.cache_clear()
    yield
    settings_file._load.cache_clear()


@pytest.fixture
def stale_guide() -> Incident:
    return Incident(
        source="checks",
        resource="jellyfin-guide",
        summary="Listings end in four hours",
        evidence=(Result("jellyfin-guide", Status.FAILING, "24.1: 4 hours"),),
    )


@pytest.fixture
def jellyfin_tool() -> FakeJellyfinHealthTool:
    return FakeJellyfinHealthTool(healthy=True)
