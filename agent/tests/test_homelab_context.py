import pytest

from clanker_on_call.agent.context import build_context
from clanker_on_call.config import CONTEXT_LIMIT, homelab_context
from clanker_on_call.incidents.models import Incident


@pytest.fixture
def context_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("CLANKER_CONTEXT_DIR", str(tmp_path))
    return tmp_path


def test_no_setting_means_no_context(monkeypatch):
    monkeypatch.delenv("CLANKER_CONTEXT_DIR", raising=False)
    assert homelab_context() == ("", [])


def test_missing_or_empty_directories_are_reported_not_fatal(context_dir, monkeypatch):
    assert homelab_context() == ("", [f"No Markdown files in clanker.context_dir {context_dir}"])
    monkeypatch.setenv("CLANKER_CONTEXT_DIR", str(context_dir / "absent"))
    text, problems = homelab_context()
    assert text == "" and "is not a directory" in problems[0]


def test_markdown_files_are_joined_in_name_order(context_dir):
    (context_dir / "b-services.md").write_text("Jellyfin runs on TrueNAS.\n")
    (context_dir / "a-homelab.md").write_text("Nick is the only operator.\n")
    (context_dir / "notes.txt").write_text("ignored")
    (context_dir / "empty.md").write_text("  \n")
    text, problems = homelab_context()
    assert text == "### a-homelab\n\nNick is the only operator.\n\n### b-services\n\nJellyfin runs on TrueNAS.\n"
    assert problems == []


def test_context_is_bounded(context_dir):
    (context_dir / "a.md").write_text("x" * (CONTEXT_LIMIT - 100))
    (context_dir / "b.md").write_text("y" * 500)
    text, problems = homelab_context()
    assert "y" not in text and "b.md and later files left out" in problems[0]


def test_context_reaches_the_instructions_only_when_present():
    incident = Incident("monitor", "ubuntu", "Disk filling")
    plain = build_context(incident, ())
    mapped = build_context(incident, (), homelab="### homelab\n\nNick is the only operator.\n")
    assert "Homelab context" not in plain.instructions
    assert mapped.instructions.endswith("Nick is the only operator.\n") and "can be out of date" in mapped.instructions


def test_the_overview_comes_first(context_dir):
    (context_dir / "grafana.md").write_text("Dashboards.\n")
    (context_dir / "homelab.md").write_text("Overview.\n")
    text, _ = homelab_context()
    assert text.index("### homelab") < text.index("### grafana")
