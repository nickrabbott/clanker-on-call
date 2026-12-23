from datetime import datetime, timezone

import pytest

from clanker_on_call.services.jellyfin import JellyfinClient
from clanker_on_call.services.vm import UbuntuMcpClient
from clanker_on_call.services.xmltv import XMLTVFile

END = datetime(2026, 12, 21, 18, tzinfo=timezone.utc)


@pytest.fixture
def jellyfin(monkeypatch):
    api = JellyfinClient("127.0.0.1", 1, "key")  # nothing listens on port 1
    channels = [{"Number": "24.1", "Id": "a"}, {"Number": "99.1", "Id": "not looked up"}]
    monkeypatch.setattr(api, "channels", lambda: channels)
    monkeypatch.setattr(api, "guide_end", {"a": END}.__getitem__)
    return api


@pytest.fixture
def xmltv(tmp_path):
    path = tmp_path / "xmltv.xml"
    path.write_text(
        """<tv>
        <channel id="a"><lcn>24.1</lcn></channel>
        <channel id="a"><lcn>124.1</lcn></channel>
        <channel id="empty"><lcn>36.1</lcn></channel>
        <programme channel="a" stop="20261221120000 -0600"/>
        <programme channel="a" stop="20261220180000 +0000"/>
        </tv>"""
    )
    return XMLTVFile(path)


def test_jellyfin_only_looks_up_requested_channels(jellyfin):
    assert jellyfin.guide_ends(["24.1"]) == {"24.1": END}


def test_unreachable_jellyfin_has_unknown_health(jellyfin, monkeypatch):
    def refuse(*args, **kwargs):
        raise ConnectionRefusedError

    monkeypatch.setattr("urllib.request.urlopen", refuse)
    evidence = jellyfin.probe_health()
    assert evidence["healthy"] is None
    assert evidence["code"] == "service_connection_error"


def test_xmltv_latest_stop_per_channel(xmltv):
    assert xmltv.guide_ends(["24.1", "124.1", "36.1"]) == {"24.1": END, "124.1": END, "36.1": None}


@pytest.mark.parametrize("source", ["jellyfin", "xmltv"])
def test_unknown_channel(source, request):
    with pytest.raises(ValueError, match="5.1"):
        request.getfixturevalue(source).guide_ends(["24.1", "5.1"])


def test_xmltv_invalid_file(tmp_path):
    path = tmp_path / "xmltv.xml"
    path.write_text("<tv><channel id='a'/>")
    with pytest.raises(ValueError):
        XMLTVFile(path).guide_ends(["24.1"])


def test_export_status_parses_json(monkeypatch):
    vm = UbuntuMcpClient("http://unused", "token")
    monkeypatch.setattr(vm, "call_tool", lambda name: '{"result": "success"}')
    assert vm.export_status() == {"result": "success"}
