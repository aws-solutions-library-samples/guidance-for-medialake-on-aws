"""Property-based tests for provisioner components.

Uses hypothesis to verify universal properties across randomized inputs.
"""

from unittest.mock import MagicMock, patch

from hypothesis import given, settings
from hypothesis import strategies as st

# ---------------------------------------------------------------------------
# Module-level stubs — same pattern as test_handler.py
# ---------------------------------------------------------------------------
# The provisioner's flat sibling imports, and the crhelper / requests_aws4auth
# stubs they need, are set up once in this directory's conftest — including the
# cleanup that keeps those bare names (notably ``templates``, which collides with
# the templates backend domain package) out of the rest of the session.
from constructs.data.opensearch.provisioner.handler import (  # noqa: E402
    create_or_update,
)
from constructs.data.opensearch.provisioner.indices import (  # noqa: E402
    create_rollover_index,
)
from constructs.data.opensearch.provisioner.tests._fakes import (  # noqa: E402
    FakeLambdaContext,
)

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

# Index/alias names: lowercase letters, digits, hyphens — 1..30 chars
_name_chars = st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789-")
index_names = st.text(_name_chars, min_size=1, max_size=30).filter(
    lambda s: not s.startswith("-") and not s.endswith("-")
)

# The three new payload keys that must be optional
_NEW_KEYS = ["ism_policies", "templates", "rollover_indices"]


# ---------------------------------------------------------------------------
# Alias Guard Idempotency
# ---------------------------------------------------------------------------


class TestAliasGuardIdempotency:
    """For any rollover config, if write alias exists, create_rollover_index()
    makes no changes.

    """

    @settings(max_examples=50)
    @given(
        idx_name=index_names,
        alias_write=index_names,
        alias_read=index_names,
    )
    def test_no_create_when_alias_exists(self, idx_name: str, alias_write: str, alias_read: str):
        """When write alias already exists, indices.create is never called."""
        client = MagicMock()
        client.indices.exists_alias.return_value = True

        create_rollover_index(client, idx_name, alias_write, alias_read)

        client.indices.exists_alias.assert_called_once_with(name=alias_write)
        client.indices.create.assert_not_called()


# ---------------------------------------------------------------------------
# Backward Compatibility with Missing Payload Keys
# ---------------------------------------------------------------------------


class TestBackwardCompatibilityMissingKeys:
    """For any payload missing any subset of new keys, handler completes
    successfully.

    """

    @settings(max_examples=50)
    @given(
        missing_keys=st.lists(st.sampled_from(_NEW_KEYS), min_size=1, max_size=3, unique=True),
    )
    def test_handler_succeeds_with_missing_keys(self, missing_keys: list[str]):
        """Handler completes without error when any subset of new keys is absent."""
        # Build a full payload, then remove the selected keys
        props: dict = {
            "ism_policies": [{"id": "p1", "body": {"policy": {}}}],
            "templates": [{"name": "t1", "body": {"index_patterns": ["x-*"]}}],
            "rollover_indices": [
                {
                    "name": "x-000001",
                    "alias_write": "x-write",
                    "alias_read": "x-read",
                }
            ],
            "indices": [{"name": "assets-0001"}],
            "categories": [
                {
                    "name": "cat",
                    "index_patterns": ["x-*"],
                    "allowed_actions": ["crud"],
                    "lambda_role_arns": ["arn:aws:iam::123456789012:role/r"],  # noqa
                }
            ],
        }
        for key in missing_keys:
            props.pop(key, None)

        event = {"RequestType": "Create", "ResourceProperties": props}

        mock_client = MagicMock()
        # The handler waits for cluster readiness before provisioning; a bare
        # MagicMock never reports a usable status, so the readiness loop would
        # retry until its deadline.
        mock_client.cluster.health.return_value = {"status": "green"}
        with (
            patch(
                "constructs.data.opensearch.provisioner.handler._get_client",
                return_value=mock_client,
            ),
            patch("constructs.data.opensearch.provisioner.handler.create_or_update_ism_policy"),
            patch("constructs.data.opensearch.provisioner.handler.create_or_update_index_template"),
            patch("constructs.data.opensearch.provisioner.handler.create_rollover_index"),
            patch("constructs.data.opensearch.provisioner.handler.create_index_if_not_exists"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_fgac_role"),
            patch("constructs.data.opensearch.provisioner.handler.upsert_role_mapping"),
        ):
            result = create_or_update(event, FakeLambdaContext())

        assert result == "opensearch-provisioner-v2"
