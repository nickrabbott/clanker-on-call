from types import SimpleNamespace as Obj
from unittest.mock import Mock

import pytest

from deploy import maintenance_helper as helper
import maintenance_server


def package(name, archive):
    origin = Obj(origin="Ubuntu", archive=archive, trusted=True)
    return Obj(fullname=name, _pkg=Obj(selected_state=0), is_installed=True,
               installed=Obj(version="1"), candidate=Obj(version="2", origins=[origin]),
               marked_delete=False, marked_downgrade=False, is_upgradable=True, mark_install=Mock())


class Cache(list):
    broken_count = 0

    def get_changes(self):
        return self


def test_security_closure():
    patch, dep = package("patch", "jammy-security"), package("lib", "jammy-updates")
    changes = helper.packages(Cache([patch, dep]), "security", 2)
    patch.mark_install.assert_called_once()
    dep.mark_install.assert_not_called()
    assert [(p["name"], p["security"]) for p in changes] == [("lib", False), ("patch", True)]
    dep.candidate.origins[0].trusted = False
    with pytest.raises(ValueError):
        helper.packages(Cache([patch, dep]), "security", 2)


def test_unsafe_changes():
    for attr in ("marked_delete", "marked_downgrade"):
        patch = package("patch", "jammy-security")
        setattr(patch, attr, True)
        with pytest.raises(ValueError):
            helper.packages(Cache([patch]), "security", 2)


def test_changed_digest_and_installed_versions(monkeypatch):
    cache = Mock()
    cache.__getitem__ = Mock(return_value=Obj(installed=Obj(version="1")))
    monkeypatch.setattr(helper, "plan", lambda scope: (dict(digest="a", packages=[dict(name="p", target="2")]), cache))
    monkeypatch.setattr(helper, "check_idle", Mock())
    with pytest.raises(ValueError, match="changed"):
        helper.apply("security", "b")
    cache.commit.assert_not_called()
    with pytest.raises(ValueError, match="mismatch"):
        helper.apply("security", "a")
    cache.commit.assert_called_once_with(allow_unauthenticated=False)


def test_reboot_requires_guest_grant_and_marker(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_SCOPES", "security")
    with pytest.raises(ValueError, match="disabled"):
        maintenance_server.invoke("submit", "reboot")
    monkeypatch.setattr(helper, "plan", lambda scope: (dict(digest="a", reboot_required=False), None))
    monkeypatch.setattr(helper, "check_idle", Mock())
    with pytest.raises(ValueError, match="not required"):
        helper.apply("reboot", "a")


def test_worker_unit_distinct_from_listener(tmp_path, monkeypatch):
    import io
    import json
    run = Mock()
    monkeypatch.setattr(helper.subprocess, "run", run)
    monkeypatch.setattr(helper, "ROOT", tmp_path)
    request = json.dumps(dict(action="submit", scope="security", digest="a" * 64))
    monkeypatch.setattr(helper.sys, "stdin", io.StringIO(request + "\n" + request))
    helper.main()
    assert "--unit=clanker-maintenance-job" in run.call_args.args[0]
    with pytest.raises(FileExistsError):
        helper.main()
    run.assert_called_once()


@pytest.mark.parametrize("scope", ["security", "all"])
def test_driver_transition(scope):
    driver = package("driver-535", "jammy-security")
    replacement = package("driver-580", "jammy-updates")
    replacement.is_installed = False
    replacement.installed = None
    other = package("other", "stable")
    held = package("held", "jammy-security")
    held._pkg.selected_state = 2
    cache = Cache([driver, replacement, other, held])
    changes = []
    cache.get_changes = lambda: changes
    driver.mark_install.side_effect = lambda **kwargs: changes.extend([driver, replacement]) if kwargs["auto_inst"] else None
    other.mark_install.side_effect = lambda **kwargs: changes.append(other)
    plan = helper.packages(cache, scope, 2)
    expected = ["driver-535", "driver-580"] + (["other"] if scope == "all" else [])
    assert [p["name"] for p in plan] == expected
    assert plan[1]["current"] is None
    replacement.mark_install.assert_not_called()
    held.mark_install.assert_not_called()
    replacement._pkg.selected_state = 2
    with pytest.raises(ValueError, match="Unsafe"):
        helper.packages(cache, scope, 2)


def test_initial_install_preview_only(monkeypatch):
    monkeypatch.setenv("MAINTENANCE_SCOPES", "")
    run = Mock(return_value=Obj(stdout='{"scope":"security"}'))
    monkeypatch.setattr(maintenance_server.subprocess, "run", run)
    assert maintenance_server.invoke("preview", "security")["preview_only"] is True
    for scope in ("security", "all", "reboot"):
        with pytest.raises(ValueError, match="disabled"):
            maintenance_server.invoke("submit", scope, "a" * 64)
    run.assert_called_once()
