import pytest
from pydantic import ValidationError

from clanker_on_call.incidents.policy import Criticality, resolve_policy


@pytest.mark.parametrize("tier,failures,unknowns,unsuccessful", [
    (Criticality.LOW, 4, 6, 8),
    (Criticality.MEDIUM, 3, 4, 6),
    (Criticality.HIGH, 2, 3, 4),
])
def test_service_defaults(tier, failures, unknowns, unsuccessful):
    policy = resolve_policy(tier)
    assert policy.failure_threshold == failures
    assert policy.unknown_threshold == unknowns
    assert policy.unsuccessful_threshold == unsuccessful
    assert policy.recovery_threshold == 2


def test_check_override_is_local():
    assert resolve_policy() == resolve_policy(Criticality.MEDIUM)
    guide = resolve_policy(Criticality.HIGH, unknown_threshold=6, unsuccessful_threshold=8)
    assert guide.unknown_threshold == 6
    assert guide.failure_threshold == 2
    assert resolve_policy(Criticality.HIGH).unknown_threshold == 3


@pytest.mark.parametrize("settings", [
    {"unknown_threshold": 0}, {"failure_threshold": True}, {"recovery_threshold": -1},
    {"unknown_threshold": "4"}, {"unsuccessful_threshold": 3}, {"typo": 1},
])
def test_reject_bad_thresholds(settings):
    with pytest.raises(ValidationError):
        resolve_policy(**settings)
