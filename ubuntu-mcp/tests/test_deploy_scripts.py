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
    names |= {name for name in ("server.py", "readers.py", "maintenance_server.py", "requirements.txt") if name in text}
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


def local_imports(name):
    text = (ROOT / name).read_text()
    modules = set(re.findall(r"^(?:from|import) (\w+)", text, re.M))
    return {f"{module}.py" for module in modules if (ROOT / f"{module}.py").is_file()}


def test_every_shipped_module_ships_what_it_imports():
    for target in ("mcp", "maintenance"):
        shipped = {name for name in extracted(target) if name.endswith(".py") and "/" not in name}
        for name in shipped:
            assert local_imports(name) <= shipped, (target, name)


def test_every_extracted_file_exists():
    for name in extracted("mcp") | extracted("maintenance"):
        assert (ROOT / name).is_file(), name


def test_safeguards_are_present():
    assert "refs/heads/main" in DEPLOY and "rev-parse FETCH_HEAD" in DEPLOY
    assert "^[0-9a-f]{40}$" in DEPLOY and "^(mcp|maintenance|both)$" in DEPLOY
    assert "env -i" in DEPLOY and "flock -n" in DEPLOY
    bootstrap = (ROOT / "bootstrap-runner.sh").read_text()
    assert '/usr/local/sbin/deploy-clanker ""' in bootstrap


def stamp_block():
    text = (ROOT / "install.sh").read_text()
    return re.search(r"# Record the installed revision.*?chmod 644 \"\$CONFIG/revision\"\n", text, re.S).group(0)


def run_stamp(directory, config):
    import subprocess

    subprocess.run(["bash", "-euc", f'CONFIG="$1"\n{stamp_block()}', "stamp", str(config)], cwd=directory,
                   check=True, env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(config)})
    return (config / "revision").read_text().strip()


def test_install_records_the_checkout_revision(tmp_path):
    import subprocess

    repo, config = tmp_path / "repo", tmp_path / "config"
    (repo / "ubuntu-mcp").mkdir(parents=True)
    config.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "ubuntu-mcp" / "server.py").write_text("one\n")
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "one"], check=True)
    head = subprocess.run([*git, "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True).stdout.strip()
    assert run_stamp(repo / "ubuntu-mcp", config) == head
    (repo / "ubuntu-mcp" / "__pycache__").mkdir()  # untracked files do not count as changes
    assert run_stamp(repo / "ubuntu-mcp", config) == head
    (repo / "ubuntu-mcp" / "server.py").write_text("two\n")
    assert run_stamp(repo / "ubuntu-mcp", config) == f"{head}-dirty"
    outside = tmp_path / "extracted"
    outside.mkdir()
    assert run_stamp(outside, config) == "unknown (installed outside a Git checkout)"


def test_runner_records_its_verified_sha_after_installing():
    install = DEPLOY.index('"${clean[@]}" /bin/bash ./install.sh)')
    assert DEPLOY.index('printf \'%s\\n\' "$revision" > /etc/clanker-on-call-mcp/revision') > install
