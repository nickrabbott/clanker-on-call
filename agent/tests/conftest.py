import pytest

from clanker_on_call.incidents.models import Incident
from clanker_on_call.monitoring.checks.runner import Result, Status
from tests.fakes.tools import FakeJellyfinHealthTool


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
