"""Name ownership: only the <prefix>-<env>- boundary owns a name."""

import pytest
from deployment_residue.scope import Scope, cloudfront_owner_matcher


@pytest.mark.parametrize(
    "name,expected",
    [
        ("m2-dev-core", True),
        ("m2_dev_core", True),
        ("/m2/dev/edge/x", True),
        ("m2cv6-dev-core", False),
        ("m21-dev-core", False),
        ("m2-dev2-core", False),
        ("m2-devx", False),
        ("m2-prod-core", False),
        ("m2", False),
        ("", False),
    ],
)
def test_matches_boundary(name, expected):
    assert Scope("m2", "dev").matches(name) is expected


def test_two_envs_do_not_match_each_other():
    assert Scope("m2-dev", "x").matches("m2-dev2-x-a") is False
    assert Scope("m2", "dev2").matches("m2-dev-core") is False


def test_environment_is_required_and_prefix_validated():
    with pytest.raises(ValueError):
        Scope("m2", "")
    with pytest.raises(ValueError):
        Scope("m", "dev")
    with pytest.raises(ValueError):
        Scope("M2/..", "dev")


def test_excluded_and_protected_names_never_match():
    scope = Scope("m2", "dev", exclude_stacks=["m2-dev-PreDeploymentValidationStack"])
    assert not scope.matches("m2-dev-PreDeploymentValidationStack")


def test_path_and_waf_log_names():
    scope = Scope("m2", "dev")
    assert scope.matches_path("aws-waf-logs-m2-dev-edge")
    assert not scope.matches_path("aws-waf-logs-m2cv6-dev-edge")
    assert scope.matches_path("/aws/lambda/m2-dev-fn")
    assert not scope.matches_path("/aws/lambda/m21-dev-fn")


def test_cloudfront_matcher_squashed_names():
    owns = cloudfront_owner_matcher("m2", "dev")
    assert owns("m2-dev-UI-policy") and owns("m2devUIStack")
    assert not owns("m2dev2UIStack") and not owns("m2cv6-dev-x") and not owns("m2devx")
