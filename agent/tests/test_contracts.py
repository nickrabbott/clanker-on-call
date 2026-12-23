import pytest
from pydantic import Field, ValidationError

from clanker_on_call.agent.models import Report
from clanker_on_call.config import Limits
from clanker_on_call.tools.registry import Arguments, ToolSpec


class ReadLogs(Arguments):
    lines: int = Field(ge=1, le=200)


def test_schema_and_local_validation_agree():
    spec = ToolSpec("logs", "Recent export logs", ReadLogs)
    schema = spec.input_model.model_json_schema()
    assert schema["properties"]["lines"]["maximum"] == 200
    assert schema["additionalProperties"] is False
    assert spec.input_model.model_validate({"lines": 5}) == ReadLogs(lines=5)
    for invalid in ({"lines": "5"}, {"lines": 201}, {"lines": 1, "path": "/tmp"}):
        with pytest.raises(ValidationError):
            spec.input_model.model_validate(invalid)


def test_model_cannot_supply_incident_state():
    with pytest.raises(ValidationError):
        Report.model_validate({"summary": "Done", "evidence_ids": [], "state": "resolved"})


def test_budget_configuration(monkeypatch, tmp_path):
    path = tmp_path / "turns"
    path.write_text("4\n")
    monkeypatch.setenv("CLANKER_MAX_TURNS", "2")
    monkeypatch.setenv("CLANKER_MAX_TURNS_FILE", str(path))
    assert Limits.from_env().max_turns == 4
    path.write_text("0")
    with pytest.raises(ValidationError):
        Limits.from_env()


def test_default_polling_only_checks(monkeypatch, caplog):
    from clanker_on_call import __main__ as app

    class Check:
        name = "guide"

        def check(self):
            return False, "private evidence"

    class EndCycle(Exception):
        pass

    def stop(interval):
        assert interval == 10
        raise EndCycle

    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("INVESTIGATE", "true")
    monkeypatch.setenv("CHECK_INTERVAL", "10")
    monkeypatch.delenv("CHECK_INTERVAL_FILE", raising=False)
    monkeypatch.setattr(app, "load_checks", lambda: [Check()])
    monkeypatch.setattr(app.time, "sleep", stop)
    with caplog.at_level("INFO"), pytest.raises(EndCycle):
        app.main()
    assert "guide failing" in caplog.text
    assert "private evidence" not in caplog.text
