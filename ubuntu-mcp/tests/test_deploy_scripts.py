"""Static guards for the root-owned deploy script, which only runs on the VM."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
DEPLOY = (ROOT / "deploy/deploy-clanker").read_text()


def extracted(target):
    match = re.search(rf"extract {target} (.+?)\n\s*(?:#|\()", DEPLOY, re.S)
    return set(match.group(1).replace("\\\n", " ").split())


def referenced(installer):
    text = (ROOT / installer).read_text()
    names = set(re.findall(r"\bdeploy/[\w.-]+", text))
    names |= {name for name in ("server.py", "maintenance_server.py", "requirements.txt") if name in text}
    return names | {installer}


def test_mcp_target_ships_every_file_install_sh_uses():
    assert referenced("install.sh") <= extracted("mcp")


def test_maintenance_target_matches_the_original_deploy():
    original = (ROOT / "deploy/deploy-clanker-maintenance").read_text()
    files = [name for name in re.search(r"for file in (.+?); do", original, re.S).group(1).split() if name != "\\"]
    expanded = set()
    for name in files:
        if name.startswith("deploy/{"):
            expanded |= {"deploy/" + part for part in name[len("deploy/{"):-1].split(",")}
        else:
            expanded.add(name)
    assert expanded == extracted("maintenance")


def test_every_extracted_file_exists():
    for name in extracted("mcp") | extracted("maintenance"):
        assert (ROOT / name).is_file(), name


def test_safeguards_are_present():
    assert "refs/heads/main" in DEPLOY and "rev-parse FETCH_HEAD" in DEPLOY
    assert "^[0-9a-f]{40}$" in DEPLOY and "^(mcp|maintenance|both)$" in DEPLOY
    assert "env -i" in DEPLOY and "flock -n" in DEPLOY
    bootstrap = (ROOT / "bootstrap-runner.sh").read_text()
    assert '/usr/local/sbin/deploy-clanker ""' in bootstrap
