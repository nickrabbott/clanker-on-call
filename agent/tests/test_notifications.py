import asyncio
import json
import logging
from unittest.mock import patch

import httpx2
import pytest

from clanker_on_call.__main__ import cli
from clanker_on_call.config import SettingError
from clanker_on_call.notifications import Notification, send_test
from clanker_on_call.notifications.slack import SlackWebhook


URL = "https://hooks.slack.com/services/" + "test/channel/private-token"


def test_report_notice_is_bounded_and_keeps_conditions_intact():
    from clanker_on_call.notifications.messages import investigation_notice

    report = {
        "summary": "Guide behind (call_1234). https://private.invalid/path token=private",
        "recommendation": "Wait for the next refresh.",
        "hypothesis": "Import delayed.",
    }
    body = investigation_notice("12345678", None, report, "").body
    assert "Findings\nGuide behind." in body
    assert "Recommended action\nWait for the next refresh." in body
    assert "Assessment\nImport delayed." in body
    assert "private" not in body and "call_1234" not in body
    report.update(summary="long " * 500, recommendation="Restart " * 100, hypothesis="long " * 500)
    body = investigation_notice("12345678", None, report, "").body
    assert len(body) < 600 and "Assessment" not in body
    assert "Restart" not in body and "full recommendation" in body


def test_provider_is_replaceable():
    messages = []

    class Recorder:
        async def send(self, notification: Notification) -> None:
            messages.append(notification)

    asyncio.run(send_test(Recorder()))
    assert len(messages) == 1
    assert "Test notification" in messages[0].title


@pytest.mark.parametrize("url", [
    "http://hooks.slack.com/services/team/channel/token",
    "https://hooks.slack.com.example.com/services/team/channel/token",
    URL + "?other=1",
])
def test_invalid_webhook(url):
    with pytest.raises(SettingError) as error:
        SlackWebhook(url)
    assert url not in str(error.value)


@pytest.mark.parametrize("status,body,exit_code", [
    (200, "ok", 0), (200, "private-token", 1), (302, "", 1), (429, "", 1),
    (500, "private-token", 1), (None, "", 1),
])
def test_slack_delivery(status, body, exit_code, tmp_path, monkeypatch, capsys, caplog):
    secret = tmp_path / "webhook"
    secret.write_text(URL + "\n")
    monkeypatch.setenv("SLACK_WEBHOOK_URL_FILE", str(secret))
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "unused")
    requests = []

    def handle(request):
        requests.append(request)
        if status is None:
            raise httpx2.ReadTimeout(URL)
        return httpx2.Response(status, text=body, headers={"Location": "https://example.org"})

    client = httpx2.AsyncClient
    with caplog.at_level(logging.INFO), patch.object(
        httpx2, "AsyncClient", lambda **kw: client(transport=httpx2.MockTransport(handle), **kw)
    ):
        assert cli(["notify", "test"]) == exit_code
    assert len(requests) == 1
    assert requests[0].method == "POST" and str(requests[0].url) == URL
    data = json.loads(requests[0].content)
    assert "Test notification" in data["text"]
    assert "channel" not in data and "private-token" not in data["text"]
    out = capsys.readouterr()
    assert "private-token" not in out.err + out.out + caplog.text


def test_beta_routing(tmp_path, monkeypatch):
    from clanker_on_call.runtime import Runtime

    monkeypatch.setenv("CLANKER_SLACK_ALERTS", "true")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", URL)
    monkeypatch.delenv("SLACK_WEBHOOK_URL_FILE", raising=False)
    monkeypatch.delenv("BETA_SLACK_WEBHOOK_URL", raising=False)
    secret = tmp_path / "beta"
    monkeypatch.setenv("BETA_SLACK_WEBHOOK_URL_FILE", str(secret))
    with patch.object(SlackWebhook, "send", autospec=True) as send:
        with pytest.raises(SettingError, match="slack.beta_webhook_url"):
            cli(["notify", "test", "--beta"])
        send.assert_not_called()
        beta = URL.replace("channel", "beta")
        secret.write_text(beta)
        assert cli(["notify", "test", "--beta"]) == 0
        assert send.call_args.args[0]._url == beta
        assert cli(["notify", "test"]) == 0
        assert send.call_args.args[0]._url == URL

    runtime = Runtime.__new__(Runtime)
    with patch("clanker_on_call.runtime.Runtime", return_value=runtime), patch.object(
        runtime, "run", return_value={"reason": "completed"}
    ), patch("uvicorn.run"), patch("clanker_on_call.web.dashboard"):
        cli(["serve", "--beta"])
        assert runtime.notification_provider()._url == beta
        cli(["investigate", "test", "--beta"])
        assert runtime.notification_provider()._url == beta
        monkeypatch.setenv("CLANKER_SLACK_ALERTS", "false")
        assert runtime.notification_provider() is None


def test_slack_report_headings_keep_model_text_plain():
    from clanker_on_call.notifications.messages import investigation_notice

    report = dict(summary="Guide behind", recommendation="Wait", hypothesis="Import delayed")
    with patch.object(httpx2.AsyncClient, "post", return_value=httpx2.Response(200, text="ok")) as post:
        asyncio.run(SlackWebhook(URL).send(investigation_notice("123", None, report, "")))
    blocks = post.call_args.kwargs["json"]["blocks"]
    assert [b["text"]["text"] for b in blocks[1:] if b["type"] == "header"] == [
        "Findings", "Recommended action", "Assessment",
    ]
    assert all(b["text"]["type"] == "plain_text" for b in blocks)


def test_redeploy_rehearsal_is_beta_only(tmp_path, monkeypatch):
    beta = URL.replace("channel", "beta")
    data = tmp_path / "production"
    monkeypatch.setenv("CLANKER_DATA", str(data))
    monkeypatch.setenv("SLACK_WEBHOOK_URL", URL)
    monkeypatch.setenv("BETA_SLACK_WEBHOOK_URL", beta)
    monkeypatch.delenv("BETA_SLACK_WEBHOOK_URL_FILE", raising=False)
    with patch.object(SlackWebhook, "send", autospec=True) as send:
        with pytest.raises(SystemExit):
            cli(["notify", "test-redeploy"])
        send.assert_not_called()
        assert cli(["notify", "test-redeploy", "--beta"]) == 0
        send.assert_awaited_once()
        client, notice = send.call_args.args
        assert client._url == beta
        assert "[SIMULATION]" in notice.title and "Jellyfin redeploy" in notice.title
        assert "Recovery verified after 60s" in notice.body
        assert notice.url is None and not data.exists()


def test_narrative_report_notice_leads_with_conclusion_and_confidence():
    from clanker_on_call.notifications.messages import investigation_notice

    report = {"conclusion": "nessus-exporter is a relic of a removed Nessus install (call_9).",
              "confidence": "high", "narrative": "Long chronology " * 200,
              "remediation": "Run `sudo systemctl disable --now nessus-exporter`, then confirm no unit requires it."}
    body = investigation_notice("12345678", None, report, "").body
    assert "Conclusion · high confidence\nnessus-exporter is a relic" in body
    assert "Recommended action\nRun `sudo systemctl disable --now nessus-exporter`" in body
    assert "Long chronology" not in body and "call_9" not in body
    report["remediation"] = "Step " * 200
    body = investigation_notice("12345678", None, report, "").body
    assert "Step" not in body and "full recommendation" in body


def test_long_recommendations_show_their_first_whole_step():
    from clanker_on_call.notifications.messages import investigation_notice

    first = "No restart was performed: the export and Jellyfin refresh both succeed (call_1)."
    report = {"conclusion": "Guide is short.", "confidence": "medium",
              "remediation": f"- {first}\n- " + "Inspect the XMLTV file's latest end time per channel. " * 6 +
                             "\n- Check again after the next cycle.\n- " + "Capture refresh logs. " * 10}
    body = investigation_notice("12345678", None, report, "").body
    assert f"Recommended action\n{first.replace(' (call_1)', '')}\n3 more steps in the dashboard." in body
    report["remediation"] = "1. " + "Too long a single step. " * 40 + "\n2. Then this."
    assert "Review the full recommendation in the dashboard." in investigation_notice("1", None, report, "").body
