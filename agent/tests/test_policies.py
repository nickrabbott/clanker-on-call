import pytest

from clanker_on_call.policies.permissions import DenyAllPolicy, Policy
from clanker_on_call.tools.registry import Arguments
from tests.fakes.policies import AllowAllPolicy


@pytest.mark.parametrize(
    "policy, expected",
    [
        pytest.param(AllowAllPolicy(), True, id="allow"),
        pytest.param(DenyAllPolicy(), False, id="deny"),
    ],
)
def test_policy_decision(policy: Policy, expected: bool, stale_guide, jellyfin_tool):
    decision = policy.evaluate(
        incident=stale_guide, tool_spec=jellyfin_tool.spec, arguments=Arguments()
    )
    assert decision.allowed is expected
