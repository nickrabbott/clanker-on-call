import asyncio
from dataclasses import replace
from unittest.mock import Mock

import pytest

from clanker_on_call.history import History
from clanker_on_call.incidents.models import Incident
from clanker_on_call.incidents.policy import resolve_policy
from clanker_on_call.monitoring.checks.health import TrueNasVmsProbe
from clanker_on_call.monitoring.checks.runner import run_check, Status
from clanker_on_call.policies.permissions import GuideReads, RemediationPolicy
from clanker_on_call.tools.registry import Arguments
from clanker_on_call.tools.vm import StartVm


@pytest.fixture
def active(tmp_path):
    history = History(tmp_path)
    nas = Mock()
    nas.probe_health.return_value = {"healthy": True}
    nas.vms.return_value = {"missing": [], "vms": [
        dict(name="build", id=7, expected_running=True, state="STOPPED")
    ]}
    nas.start_vm.return_value = {"outcome": "accepted"}
    probe = TrueNasVmsProbe(nas, None, None)
    probe.verification = history.verification_for
    result = run_check(probe)
    for _ in range(2):
        history.record([{"name": probe.name, "status": result.status.value}], "",
                       policies={probe.name: resolve_policy("high")})
    run = Incident("monitor", probe.name, f"{probe.name} failing. Latest check: {result.summary}")
    identifier = history.reserve_open(run, 20, 120)
    return run, probe, StartVm(nas, history, identifier, str(run.id), run.summary,
                               frozenset({"build"}), None, None)


def test_single_attempt_and_target_verification(active):
    run, probe, tool = active
    policy = RemediationPolicy(tool.run_id, probe.name)
    assert policy.evaluate(run, tool.spec, Arguments()).allowed
    assert not GuideReads().evaluate(run, tool.spec, Arguments()).allowed
    assert asyncio.run(tool.execute(Arguments()))["outcome"] == "accepted"
    assert asyncio.run(tool.execute(Arguments()))["outcome"] == "not started"
    tool.nas.start_vm.assert_called_once()
    assert tool.nas.start_vm.call_args.args[0] == 7
    guests = tool.nas.vms.return_value["vms"]
    guest = guests.pop()
    assert run_check(probe).status == Status.UNKNOWN
    guests.append(dict(guest, id=8, state="RUNNING"))
    assert run_check(probe).status == Status.UNKNOWN
    guests[0].update(id=7, expected_running=False, state="STOPPED")
    assert run_check(probe).status == Status.FAILING
    guests[0]["state"] = "RUNNING"
    assert run_check(probe).status == Status.OK


@pytest.mark.parametrize("change", [{"state": "RUNNING"}, {"state": "SUSPENDED"}, {"id": 8},
                                    {"name": "other"}, {"expected_running": False}])
def test_changed_guest(active, change):
    _, _, tool = active
    tool.nas.vms.return_value["vms"][0].update(change)
    asyncio.run(tool.execute(Arguments()))
    tool.nas.start_vm.assert_not_called()


def test_no_grant_or_ambiguous_inventory(active):
    _, _, tool = active
    asyncio.run(replace(tool, grants=frozenset()).execute(Arguments()))
    asyncio.run(replace(tool, run_id="other").execute(Arguments()))
    guests = tool.nas.vms.return_value["vms"]
    guests.append(dict(guests[0], name="other", id=9))
    asyncio.run(tool.execute(Arguments()))
    tool.nas.start_vm.assert_not_called()
