import pytest

from clanker_on_call.incidents.models import Incident
from clanker_on_call.monitoring.checks.runner import Result, Status
import os

from clanker_on_call import config, settings_file
from tests.fakes.tools import FakeJellyfinHealthTool


@pytest.fixture(autouse=True)
def settings_from_environment(monkeypatch):
    """Test double for the settings source.

    Production reads settings only from the CLANKER_CONFIG file. Most tests set
    individual settings with monkeypatch.setenv(NAME, value) instead of writing
    TOML, so here the test environment stands in for the parsed file: a NAME
    or NAME_FILE variable behaves exactly like the setting the file would map
    to it. A test that sets CLANKER_CONFIG gets the real file instead, which is
    how tests/test_settings_file.py covers parsing. An operator's own
    CLANKER_CONFIG never leaks in.
    """
    monkeypatch.delenv("CLANKER_CONFIG", raising=False)
    settings_file._load.cache_clear()
    real = config._file_settings

    def settings() -> dict[str, str]:
        if os.environ.get("CLANKER_CONFIG"):
            return real()
        return dict(os.environ)

    monkeypatch.setattr(config, "_file_settings", settings)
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
