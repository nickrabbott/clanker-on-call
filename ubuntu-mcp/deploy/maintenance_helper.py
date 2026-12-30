#!/usr/bin/python3 -I
"""Root-owned Ubuntu helper. Accept only a fixed operation and a plan digest on stdin."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path("/var/lib/clanker-maintenance")
SCOPES = ("security", "all", "reboot")


def security(version):
    return any(o.trusted and o.origin in {"Ubuntu", "UbuntuESM", "UbuntuESMApps"}
               and o.archive.endswith("-security") for o in version.origins)


def packages(cache, scope, held):
    if cache.broken_count:
        raise ValueError("Broken packages")
    if scope not in ("security", "all"):
        raise ValueError("Invalid scope")
    # Freeze the initial candidates before APT adjusts dependency marks.
    seeds = [pkg for pkg in cache
             if pkg.is_installed and pkg.is_upgradable and pkg._pkg.selected_state != held
             and (scope == "all" or security(pkg.candidate))]
    for pkg in seeds:
        pkg.mark_install(auto_fix=True, auto_inst=True, from_user=False)
    changes = []
    for pkg in cache.get_changes():
        if (pkg.marked_delete or pkg.marked_downgrade or pkg._pkg.selected_state == held
                or not pkg.candidate or not any(o.trusted for o in pkg.candidate.origins)):
            raise ValueError("Unsafe package plan")
        changes.append({"name": pkg.fullname, "current": pkg.installed.version if pkg.installed else None,
                        "target": pkg.candidate.version, "security": security(pkg.candidate)})
    if cache.broken_count or len(changes) > 500 or (
        scope == "security" and changes and not any(p["security"] for p in changes)
    ):
        raise ValueError("Unsupported package plan")
    return sorted(changes, key=lambda p: p["name"])


def plan(scope):
    if scope not in SCOPES:
        raise ValueError("Invalid scope")
    reboot = Path("/run/reboot-required").exists()
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    cache = None
    changes = []
    if scope != "reboot":
        import apt
        import apt_pkg
        cache = apt.Cache()
        changes = packages(cache, scope, apt_pkg.SELSTATE_HOLD)
    payload = dict(scope=scope, boot=boot, reboot_required=reboot, packages=changes)
    payload["digest"] = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return payload, cache


def check_idle():
    if subprocess.check_output(["/usr/bin/systemctl", "show", "tvguide.service",
                                "-p", "ActiveState", "--value"], timeout=5).strip() != b"inactive":
        raise ValueError("Export busy or unavailable")


def apply(scope, digest):
    current, cache = plan(scope)
    if current["digest"] != digest:
        raise ValueError("Plan changed")
    check_idle()
    if scope == "reboot":
        if not current["reboot_required"]:
            raise ValueError("Reboot not required")
        for unit in ("apt-daily.service", "apt-daily-upgrade.service"):
            if subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", unit], timeout=5).returncode != 3:
                raise ValueError("APT busy")
        subprocess.run(["/usr/bin/systemctl", "reboot", "--no-block"], check=True)
    else:
        if not current["packages"] or not cache.commit(allow_unauthenticated=False):
            raise ValueError("Update incomplete")
        cache.open()
        for change in current["packages"]:
            installed = cache[change["name"]].installed
            if not installed or installed.version != change["target"]:
                raise ValueError("Installed version mismatch")


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "worker":
        scope, digest = sys.argv[2:]
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError
        result = ROOT / digest
        try:
            apply(scope, digest)
        except Exception:
            result.write_text("failed")
            raise
        result.write_text("complete")
        return
    request = json.loads(sys.stdin.readline(512))
    scope, action = request["scope"], request["action"]
    if scope not in SCOPES:
        raise ValueError
    if action == "preview":
        print(json.dumps(plan(scope)[0]))
        return
    digest = request["digest"]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError
    result = ROOT / digest
    if action == "status":
        print(json.dumps({"state": result.read_text() if result.exists() else "unknown"}))
        return
    if action != "submit":
        raise ValueError
    ROOT.mkdir(mode=0o700, exist_ok=True)
    # A single transient unit survives MCP restarts and serializes guest operations.
    with result.open("x") as handle:
        handle.write("running")
    try:
        subprocess.run(["/usr/bin/systemd-run", "--quiet", "--collect", "--unit=clanker-maintenance-job",
                        "--setenv=DEBIAN_FRONTEND=noninteractive", "--setenv=NEEDRESTART_MODE=a",
                        "/usr/bin/python3", "-I", os.path.abspath(__file__), "worker", scope, digest],
                       check=True, timeout=10)
    except Exception:
        result.write_text("unconfirmed")
        raise
    print(json.dumps({"state": "submitted"}))


if __name__ == "__main__":
    main()
