import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx2 as httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from clanker_on_call.agent.loop import investigate
from clanker_on_call.agent.models import StopReason
from clanker_on_call.config import Limits, model_provider
from clanker_on_call.incidents.models import Incident
from clanker_on_call.policies.permissions import GuideReads
from clanker_on_call.providers import chatgpt as auth
from clanker_on_call.providers.openai import OpenAIModel
from clanker_on_call.tools.registry import ToolSpec


@pytest.fixture
def private(monkeypatch, tmp_path):
    monkeypatch.setenv("CLANKER_AUTH_DIR", str(tmp_path / "auth"))
    monkeypatch.delenv("CLANKER_AUTH_DIR_FILE", raising=False)


def test_state_and_duplicates():
    assert auth.callback("/auth/callback?state=x&code=y", "x")["code"] == "y"
    assert auth.callback("/auth/callback?state=x&code=y", "z") is None
    assert auth.callback("/auth/callback?state=x&code=y&code=z", "x") is None


@pytest.mark.parametrize("wrong_nonce", [False, True])
def test_login_rotation_and_logout(private, monkeypatch, wrong_nonce, capsys):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    nonce = None

    def browser(record, verifier, challenge):
        nonlocal nonce
        nonce = challenge
        return "issued", "code", "http://127.0.0.1:1234/auth/callback"

    def server(request):
        if request.url.path.endswith("jwks.json"):
            return httpx.Response(200, json={"keys": [dict(public, kid="test")]})
        if request.url.path.endswith("openid-configuration"):
            return httpx.Response(200, json={"revocation_endpoint": auth.ISSUER + "/revoke"})
        data = parse_qs(request.content.decode())
        assert data["client_id"] == ["issued"]
        if request.url.path == "/revoke":
            assert data["token"] == ["rotated"]
            return httpx.Response(200)
        if "refresh_token" in data:
            assert data["refresh_token"] == ["private"]
            return httpx.Response(200, json=dict(access_token="next", refresh_token="rotated",
                                                  expires_in=3600))
        now = int(time.time())
        payload = dict(sub="test-user", iss=auth.ISSUER, aud="issued", exp=now+600, iat=now,
                       nonce="wrong" if wrong_nonce else nonce)
        token = jwt.encode(payload, key, algorithm="RS256", headers={"kid": "test"})
        return httpx.Response(200, json=dict(id_token=token, scope=auth.DIRECT, expires_in=1,
                                              access_token="secret", refresh_token="private"))

    client = httpx.Client
    monkeypatch.setattr(auth, "authorize", browser)
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(server)))
    assert not auth.status()[0]
    if wrong_nonce:
        with pytest.raises(auth.AuthError):
            auth.login()
        assert not auth.status()[0]
        return
    auth.login()
    assert auth.path().stat().st_mode & 0o777 == 0o600
    assert auth.status()[0]
    assert auth.access_token() == "next"
    auth.logout()
    assert set(auth.read()) == {"host", "client_id"}
    assert "private" not in capsys.readouterr().out


def test_chatgpt_automation_opt_in(monkeypatch):
    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("CLANKER_AUTO", "true")
    assert model_provider() == "openai"


@pytest.mark.parametrize("mode,expected", [
    ("normal", StopReason.COMPLETED), ("over", StopReason.BUDGET_EXHAUSTED),
    ("partial", StopReason.ERROR), ("fake_id", StopReason.INCONCLUSIVE), ("corrected", StopReason.COMPLETED),
])
def test_investigation(mode, expected):
    name = "get_jellyfin_health"
    tool = SimpleNamespace(spec=ToolSpec(name, "health"), execute=AsyncMock(return_value="healthy"))
    requests = []

    def server(request):
        body = json.loads(request.content)
        requests.append(body)
        report = len(requests) >= 2
        invented = mode == "fake_id" or (mode == "corrected" and len(requests) == 2)
        args = dict(conclusion="ok", confidence="High", narrative="ok", remediation="None needed.",
                    evidence_ids=["fake" if invented else "check"]) if report else {}
        call = dict(type="function_call", name="submit_report" if report else name, namespace="clanker",
                    call_id=f"finish-{len(requests)}" if report else "check", arguments=json.dumps(args))
        usage = dict(input_tokens=10, output_tokens=10000 if mode == "over" else 10)
        event = dict(type="response.completed", response=dict(output=[call], usage=usage))
        data = "" if mode == "partial" else "data: " + json.dumps(event) + "\n\n"
        return httpx.Response(200, text=data)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            return await investigate(Incident("manual", "tv-guide", "check"),
                model=OpenAIModel(client, "test"), registry={name: tool},
                policy=GuideReads(), limits=Limits())

    assert asyncio.run(run()).reason == expected
    assert requests[0]["stream"] and not requests[0]["store"]
    assert "max_output_tokens" not in requests[0]
    if mode in {"over", "partial"}:
        tool.execute.assert_not_called()
    else:
        result = requests[1]["input"][-1]
        assert result["call_id"] == "check"
        assert "healthy" in result["output"]
    if mode in {"fake_id", "corrected"}:
        # The rejected report is answered with the reason, so the model can fix it.
        answer = requests[2]["input"][-1]
        assert answer["call_id"] == "finish-2" and "Report rejected: evidence_ids not among" in answer["output"]
        assert len(requests) == (4 if mode == "fake_id" else 3)


def test_model_picker(private, monkeypatch, capsys):
    monkeypatch.setattr(auth, "access_token", lambda: "secret")

    def catalog(url, headers, timeout):
        assert headers["Authorization"] == "Bearer secret"
        models = [dict(visibility=visibility, slug=slug, display_name=slug.upper())
                  for slug, visibility in [("b", "list"), ("hidden", "hide"), ("a", "list")]]
        return httpx.Response(200, request=httpx.Request("GET", url), json={"models": models})

    monkeypatch.setattr(httpx, "get", catalog)
    assert auth.command("list") == 0
    assert capsys.readouterr().out.splitlines() == [auth.USAGE, "b B", "a A"]


def test_authorize_without_browser(monkeypatch):
    params = {}

    class Listener:
        server_port = 54321

        def __init__(self, address, handler):
            assert address == ("127.0.0.1", 0)
            self.handler = handler

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def handle_request(self):
            from io import BytesIO
            handler = SimpleNamespace(headers={"Host": "127.0.0.1:54321"},
                path="/auth/callback?code=ok&client_id=issued&state=" + params["state"][0],
                send_response=lambda *a: None, send_header=lambda *a: None,
                end_headers=lambda: None, wfile=BytesIO())
            self.handler.do_GET(handler)

    def launch(url):
        params.update(parse_qs(url.split("?")[1]))
        return True

    monkeypatch.setattr(auth, "HTTPServer", Listener)
    monkeypatch.setattr(auth.webbrowser, "open", launch)
    result = auth.authorize({"host": "test"}, "verifier", "nonce")
    assert result == ("issued", "ok", "http://127.0.0.1:54321/auth/callback")
    assert params["code_challenge_method"] == ["S256"]
    assert params["client_id"] == ["dynamic_agent_client"]
    assert params["redirect_uri"] == [result[2]]
