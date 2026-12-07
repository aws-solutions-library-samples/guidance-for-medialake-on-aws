"""Unit tests for the AuthStack invite-only identity model.

Covers: self-signup + post_confirmation auto-assign retired

This retires the OTHER tenant-membership violation: the dead ``post_confirmation`` auto-assign
Lambda that fabricated a ``default`` membership + ``ACTIVE_TENANT`` for any
self-signup user. Bootstrap (the deploy-time seed) is the *sole* auto-provisioner.

These tests synthesize the REAL ``AuthStack`` (not the minimal isolated construct
the other auth_stack unit tests use) and assert the User Pool's CloudFormation
properties enforce the invite-only model end-to-end:

  - ``AdminCreateUserConfig.AllowAdminCreateUserOnly = true`` — self-signup is off
    (``self_sign_up_enabled=False`` in ``AuthStack._create_user_pool``).
  - ``LambdaConfig`` has NO ``PostConfirmation`` trigger — the retired handler is
    not wired, so no self-signup / confirmation path can auto-assign a tenant.

The existing ``test_auth_stack_initial_user.py`` / ``test_auth_stack_v2_trigger.py``
use a minimal inline construct that does not synthesize the real UserPool's
``self_sign_up`` / trigger surface, which is exactly the assertion gap this story
left open. Synthesizing the real stack is cheap (the Lambda asset dirs exist) and
locks the tenant-membership invariant against regression.
"""

import os
import sys

import aws_cdk as cdk
import pytest
from aws_cdk import assertions

# Add infrastructure root to path for imports (mirrors the sibling auth_stack tests).
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from stacks.auth_stack import AuthStack, AuthStackProps


@pytest.fixture
def app():
    return cdk.App()


@pytest.fixture
def env():
    return cdk.Environment(account="123456789012", region="us-east-1")


@pytest.fixture(autouse=True)
def _infrastructure_symlink():
    """Create a symlink so 'backend/src/...' Lambda asset paths resolve from CWD.

    Tests run from infra/, but the AuthStack's ``Code.from_asset`` entries are
    relative to the project root (``backend/src/auth/...``).
    """
    symlink_path = os.path.join(os.getcwd(), "backend")
    created = False
    if not os.path.exists(symlink_path):
        os.makedirs(symlink_path, exist_ok=True)
        src_symlink = os.path.join(symlink_path, "src")
        if not os.path.exists(src_symlink):
            os.symlink(os.path.join("..", "..", "backend", "src"), src_symlink)
            created = True
    yield
    if created:
        src_symlink = os.path.join(symlink_path, "src")
        if os.path.islink(src_symlink):
            os.unlink(src_symlink)
        if os.path.isdir(symlink_path) and not os.listdir(symlink_path):
            os.rmdir(symlink_path)


def _user_pool_properties(app: cdk.App, env: cdk.Environment) -> dict:
    """Synthesize the real AuthStack and return the single User Pool's Properties."""
    stack = AuthStack(
        app,
        "TestAuthInviteOnly",
        props=AuthStackProps(environment="dev", resource_prefix="ml2"),
        env=env,
    )
    template = assertions.Template.from_stack(stack)
    pools = template.find_resources("AWS::Cognito::UserPool")
    assert len(pools) == 1, f"Expected exactly one User Pool, got {len(pools)}"
    return next(iter(pools.values()))["Properties"]


class TestInviteOnlyIdentityModel:
    """AC #5 — self-signup is disabled; bootstrap is the sole auto-provisioner."""

    def test_self_signup_disabled(self, app, env):
        """The User Pool allows admin-created users only (self-signup off)."""
        props = _user_pool_properties(app, env)
        admin_create = props.get("AdminCreateUserConfig", {})
        assert admin_create.get("AllowAdminCreateUserOnly") is True, (
            "AdminCreateUserConfig.AllowAdminCreateUserOnly must be true for the "
            "invite-only model (self_sign_up_enabled=False)"
        )

    def test_no_post_confirmation_trigger(self, app, env):
        """The retired post_confirmation auto-assign Lambda is NOT wired as a trigger."""
        props = _user_pool_properties(app, env)
        lambda_config = props.get("LambdaConfig", {})
        assert "PostConfirmation" not in lambda_config, (
            "LambdaConfig must not reference a PostConfirmation trigger — the "
            f"invite-only-violating auto-assign handler was retired. Got: {list(lambda_config)}"
        )

    def test_expected_triggers_only(self, app, env):
        """Only the intended triggers (CustomMessage + V2 pre-token) are configured.

        Guards against a future re-introduction of any confirmation/signup trigger
        slipping in alongside the legitimate ones.
        """
        props = _user_pool_properties(app, env)
        lambda_config = props.get("LambdaConfig", {})
        # CustomMessage (invitation email) + PreTokenGenerationConfig (V2 claims) are
        # the only expected triggers after invite-only signup.
        assert "CustomMessage" in lambda_config
        assert "PreTokenGenerationConfig" in lambda_config
        unexpected = set(lambda_config) - {"CustomMessage", "PreTokenGenerationConfig"}
        assert not unexpected, f"Unexpected Cognito Lambda triggers configured: {unexpected}"


def test_sign_in_ignores_email_case(app, env):
    """Person@Example.com and person@example.com are one account (sign-in and reset)."""
    props = _user_pool_properties(app, env)
    assert props["UsernameConfiguration"] == {"CaseSensitive": False}
