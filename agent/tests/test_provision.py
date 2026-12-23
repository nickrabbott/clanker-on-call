import io
import json
import shlex
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from clanker_on_call.__main__ import cli
from clanker_on_call.providers import chatgpt, provision


def test_provision(tmp_path, monkeypatch, capsys):
    dev = tmp_path / "dev"
    nas = tmp_path / "nas"
    monkeypatch.setenv("CLANKER_AUTH_DIR", str(dev))
    monkeypatch.delenv("CLANKER_AUTH_DIR_FILE", raising=False)
    attempts = []
    host_ids = []

    def ssh(args, *, input, **kwargs):
        assert args[-2] == "root@nas"
        assert "test-credential" not in str(args)
        script = shlex.split(args[-1])[-1]
        code, action = shlex.split(script.partition('exec docker exec -i "$1" python -c ')[2])
        attempts.append(action)
        output = io.StringIO()
        status = 0
        original = Path.read_text
        def read(path, *a, **kw):
            if str(path) == "/proc/self/mountinfo":
                return "1 2 3 4 /auth rw"
            return original(path, *a, **kw)

        saved_path = chatgpt.path
        def session_path():
            return nas / "session.json"

        with monkeypatch.context() as m:
            m.setenv("MODEL_PROVIDER", "openai")
            m.setenv("OPENAI_MODEL", "test")
            m.setenv("CLANKER_AUTO", "false")
            m.setattr(Path, "read_text", read)
            m.setattr(sys, "argv", ["-c", action])
            m.setattr(sys, "stdin", io.StringIO(input.decode()))
            m.setattr(sys, "stdout", output)
            m.setattr(chatgpt, "path", session_path)
            with patch("httpx2.get") as get:
                get.return_value.raise_for_status.return_value.json.return_value = {"models":[{"slug":"test"}]}
                try:
                    exec(code.replace("Path('/auth/session.json')", "session_path()"), {"session_path": session_path})
                except SystemExit as error:
                    status = error.code
                if action == "install" and not status:
                    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer test-credential"
        assert chatgpt.path is saved_path
        assert "test-credential" not in output.getvalue()
        return SimpleNamespace(stdout=output.getvalue().encode(), returncode=status)

    def login(record, client):
        host_ids.append(record["host"])
        record.update(client_id="issued", sub="user", refresh="rotation", access="test-credential",
                      scope=chatgpt.DIRECT, expires=9999999999)

    monkeypatch.setattr(provision.subprocess, "run", ssh)
    monkeypatch.setattr(chatgpt, "sign_in", login)
    args = ["auth", "provision", "--host", "root@nas"]
    assert cli(args) == 0
    assert attempts == ["prepare", "install"]
    assert not dev.exists()
    file = nas / "session.json"
    assert file.stat().st_mode & 0o777 == 0o600
    assert json.loads(file.read_text())["host"] == host_ids[0]
    with pytest.raises(chatgpt.AuthError, match="overwrite"):
        cli(args)
    assert len(host_ids) == 1
    assert "test-credential" not in capsys.readouterr().out


def test_refuse_ssh_options():
    with pytest.raises(chatgpt.AuthError):
        provision.provision("-oProxyCommand=bad")
