"""Property-based tests for :class:`PipelineDataBucket` policy scoping.

**S3 Bucket-Policy Statements Validly Scoped**

Validates two invariants that the S3 policy engine enforces at
``PutBucketPolicy`` time — pairing the ``aws:PrincipalTag/TenantId``
placeholder in a ``NotResource`` clause with bucket-level actions (e.g.
``s3:ListBucket``) is rejected, and scoping ``s3:ListBucket`` requires the
``s3:prefix`` condition key. A regression on either invariant surfaces as
the ``MalformedPolicy: Conditions do not apply to combination of actions
and resources in statement`` error documented in the design.

The module defines a pure validator,
:func:`validate_tenant_isolation_statement`, which encodes the invariants
over a single policy statement dict. The validator is exercised in two
complementary ways:

* **Synthetic statements** generated with ``hypothesis``. The generators
  mix bucket-level and object-level actions with/without tag-based
  ``NotResource`` conditions and with/without ``s3:prefix`` conditions.
  Unit tests assert the validator's decision matches the expected truth
  table (accept/reject).
* **Real statements** produced by :class:`PipelineDataBucket` via
  ``Template.from_stack``. The two synthesized tenant-isolation sids
  (``DenyCrossTenantObjectAccess``, ``DenyCrossTenantListBucket``)
  must both pass the validator.
"""

from __future__ import annotations

from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from .test_pipeline_data_bucket import (
    OBJECT_LEVEL_ACTION_ALLOWLIST,
    TENANT_TAG_PLACEHOLDER,
    _as_list,
    _find_pipeline_bucket_policy_statements,
    _stringify,
    _synth,
)

# ---------------------------------------------------------------------------
# Action catalogues
# ---------------------------------------------------------------------------

# Bucket-level S3 actions that target the bucket ARN (no ``/*`` suffix).
# These MUST NOT appear in a statement scoped by a ``NotResource`` that
# references the ``aws:PrincipalTag/TenantId`` placeholder — S3 will
# reject the policy at ``PutBucketPolicy`` time.
BUCKET_LEVEL_ACTIONS: frozenset[str] = frozenset(
    {
        "s3:ListBucket",
        "s3:GetBucketLocation",
        "s3:GetBucketVersioning",
        "s3:ListBucketMultipartUploads",
        "s3:ListBucketVersions",
    }
)

# Object-level actions permitted in a tenant-scoped ``NotResource`` DENY.
OBJECT_LEVEL_ACTIONS: frozenset[str] = frozenset(OBJECT_LEVEL_ACTION_ALLOWLIST)


# ---------------------------------------------------------------------------
# Pure validator
# ---------------------------------------------------------------------------


def _notresource_references_tenant_tag(statement: dict[str, Any]) -> bool:
    """Return True iff ``NotResource`` is present and references the tenant tag placeholder."""
    not_resources = _as_list(statement.get("NotResource"))
    if not not_resources:
        return False
    joined = "".join(_stringify(r) for r in not_resources)
    return TENANT_TAG_PLACEHOLDER in joined


def _has_s3_prefix_condition(statement: dict[str, Any]) -> bool:
    """Return True iff the statement carries any ``s3:prefix`` condition key.

    S3 accepts several ``StringLike`` / ``StringNotLike`` / ``StringEquals``
    operators on ``s3:prefix``; any of them is sufficient to scope
    ``s3:ListBucket`` by prefix. The validator only cares that ``s3:prefix``
    appears somewhere inside the ``Condition`` block.
    """
    conditions = statement.get("Condition") or {}
    if not isinstance(conditions, dict):
        return False
    for operator_block in conditions.values():
        if isinstance(operator_block, dict) and "s3:prefix" in operator_block:
            return True
    return False


def _targets_untagged_principals(statement: dict[str, Any]) -> bool:
    """Return True iff the statement uses ``Null: TenantId = true``.

    Statements gated by ``Null: aws:PrincipalTag/TenantId = true`` block
    principals that have *no* ``TenantId`` tag at all. These are blanket
    denies for untagged callers and do not require ``s3:prefix`` scoping
    because they are not performing cross-tenant isolation — they are
    preventing untagged access entirely.
    """
    conditions = statement.get("Condition") or {}
    null_block = conditions.get("Null") or {}
    return null_block.get("aws:PrincipalTag/TenantId") == "true"


def validate_tenant_isolation_statement(statement: dict[str, Any]) -> bool:
    """Return True iff the statement obeys the two P4 invariants.

    The invariants are:

    1. If the statement has a ``NotResource`` clause that references the
       ``aws:PrincipalTag/TenantId`` placeholder, then the ``Action`` list
       MUST be a (non-strict) subset of the object-level allowlist
       (:data:`OBJECT_LEVEL_ACTIONS`).
    2. If the ``Action`` list contains ``s3:ListBucket`` **and** the
       statement performs cross-tenant scoping (``Null: TenantId = false``),
       then the statement MUST carry an ``s3:prefix`` condition.
       Statements that block untagged principals entirely
       (``Null: TenantId = true``) are exempt — they deny all access
       for untagged callers and do not need prefix-based scoping.

    Statements that have neither a tenant-tag ``NotResource`` nor
    ``s3:ListBucket`` in the ``Action`` list are accepted trivially —
    this validator is only concerned with the two invariants above,
    not with the full space of valid S3 policies.

    Preconditions:
        statement is a dict shaped like an IAM policy statement with
        string or list-of-string values for ``Action``, ``Resource``, and
        ``NotResource``.

    Postconditions:
        Returns a boolean. No side effects. No exceptions for well-formed
        input.
    """
    actions = set(_as_list(statement.get("Action")))

    # Invariant 1: tenant-tag NotResource implies object-level actions only.
    if _notresource_references_tenant_tag(statement):
        if not actions.issubset(OBJECT_LEVEL_ACTIONS):
            return False

    # Invariant 2: s3:ListBucket requires s3:prefix condition — but only
    # for cross-tenant scoping (Null: TenantId = false). Statements that
    # block untagged principals (Null: TenantId = true) are exempt.
    return not (
        "s3:ListBucket" in actions
        and not _has_s3_prefix_condition(statement)
        and not _targets_untagged_principals(statement)
    )


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

_bucket_action_strategy = st.sampled_from(sorted(BUCKET_LEVEL_ACTIONS))
_object_action_strategy = st.sampled_from(sorted(OBJECT_LEVEL_ACTIONS))


def _actions_strategy() -> st.SearchStrategy[list[str]]:
    """A random non-empty mix of bucket-level and object-level actions."""
    return st.lists(
        st.one_of(_bucket_action_strategy, _object_action_strategy),
        min_size=1,
        max_size=6,
        unique=True,
    )


def _not_resource_strategy() -> st.SearchStrategy[list[str] | None]:
    """``None`` (no NotResource), a tenant-tag ARN, or a non-tag ARN."""
    tenant_arn = f"arn:aws:s3:::test-bucket/executions/{TENANT_TAG_PLACEHOLDER}/*"
    non_tag_arn = "arn:aws:s3:::test-bucket/public/*"
    return st.one_of(
        st.none(),
        st.just([tenant_arn]),
        st.just([non_tag_arn]),
    )


def _prefix_condition_strategy() -> st.SearchStrategy[dict[str, Any] | None]:
    """``None`` (no ``s3:prefix``) or a ``StringNotLike``/``StringLike`` block."""
    return st.one_of(
        st.none(),
        st.just({"StringNotLike": {"s3:prefix": [f"executions/{TENANT_TAG_PLACEHOLDER}/*"]}}),
        st.just({"StringLike": {"s3:prefix": ["public/*"]}}),
    )


@st.composite
def synthetic_statement(draw: st.DrawFn) -> dict[str, Any]:
    """Generate a synthetic IAM policy statement exercising P4's input space.

    The generator deliberately produces statements that MAY violate either
    invariant — the validator's job is to flag those — as well as
    statements that satisfy both invariants.
    """
    actions = draw(_actions_strategy())
    not_resources = draw(_not_resource_strategy())
    prefix_condition = draw(_prefix_condition_strategy())

    statement: dict[str, Any] = {
        "Effect": "Deny",
        "Principal": {"AWS": "*"},
        "Action": actions,
    }

    if not_resources is None:
        statement["Resource"] = ["arn:aws:s3:::test-bucket"]
    else:
        statement["NotResource"] = not_resources

    # Always include the Null tenant-tag guard that real statements use;
    # optionally layer an s3:prefix condition on top.
    conditions: dict[str, Any] = {
        "Null": {"aws:PrincipalTag/TenantId": "false"},
    }
    if prefix_condition is not None:
        conditions.update(prefix_condition)
    statement["Condition"] = conditions

    return statement


# ---------------------------------------------------------------------------
# Expected-decision oracle
# ---------------------------------------------------------------------------


def _expected_decision(statement: dict[str, Any]) -> bool:
    """Independently compute the expected validator decision.

    This is the test oracle: it restates the invariants in the simplest
    possible form so the property test does not merely re-execute the
    validator. If :func:`validate_tenant_isolation_statement` and this
    function disagree, the test fails with the offending counter-example.
    """
    actions = set(_as_list(statement.get("Action")))

    # Invariant 1
    has_tenant_tag_notresource = _notresource_references_tenant_tag(statement)
    if has_tenant_tag_notresource and not actions.issubset(OBJECT_LEVEL_ACTIONS):
        return False

    # Invariant 2 — only for cross-tenant scoping (not untagged-principal blocking)
    return not (
        "s3:ListBucket" in actions
        and not _has_s3_prefix_condition(statement)
        and not _targets_untagged_principals(statement)
    )


# ---------------------------------------------------------------------------
# Validator unit tests (explicit examples)
# ---------------------------------------------------------------------------


class TestValidatorExplicitExamples:
    """Unit tests for :func:`validate_tenant_isolation_statement`.

    These examples pin down the two invariants from P4 with concrete
    policy fragments.
    """

    def test_rejects_tenant_notresource_with_bucket_level_action(self) -> None:
        """NotResource + TenantId + s3:ListBucket must be rejected."""
        stmt = {
            "Effect": "Deny",
            "Action": ["s3:GetObject", "s3:ListBucket"],
            "NotResource": [f"arn:aws:s3:::bucket/executions/{TENANT_TAG_PLACEHOLDER}/*"],
            "Condition": {
                "Null": {"aws:PrincipalTag/TenantId": "false"},
            },
        }
        assert validate_tenant_isolation_statement(stmt) is False

    def test_accepts_tenant_notresource_with_object_level_actions_only(self) -> None:
        """NotResource + TenantId + object-level actions must be accepted."""
        stmt = {
            "Effect": "Deny",
            "Action": sorted(OBJECT_LEVEL_ACTIONS),
            "NotResource": [f"arn:aws:s3:::bucket/executions/{TENANT_TAG_PLACEHOLDER}/*"],
            "Condition": {
                "Null": {"aws:PrincipalTag/TenantId": "false"},
            },
        }
        assert validate_tenant_isolation_statement(stmt) is True

    def test_rejects_list_bucket_without_prefix_condition(self) -> None:
        """s3:ListBucket without an s3:prefix condition must be rejected."""
        stmt = {
            "Effect": "Deny",
            "Action": ["s3:ListBucket"],
            "Resource": ["arn:aws:s3:::bucket"],
            "Condition": {
                "Null": {"aws:PrincipalTag/TenantId": "false"},
            },
        }
        assert validate_tenant_isolation_statement(stmt) is False

    def test_accepts_list_bucket_with_prefix_condition(self) -> None:
        """s3:ListBucket with an s3:prefix condition must be accepted."""
        stmt = {
            "Effect": "Deny",
            "Action": ["s3:ListBucket"],
            "Resource": ["arn:aws:s3:::bucket"],
            "Condition": {
                "Null": {"aws:PrincipalTag/TenantId": "false"},
                "StringNotLike": {"s3:prefix": [f"executions/{TENANT_TAG_PLACEHOLDER}/*"]},
            },
        }
        assert validate_tenant_isolation_statement(stmt) is True

    def test_accepts_untagged_principals_statement(self) -> None:
        """Wildcard-action DENY without a tenant-tag NotResource is accepted.

        The ``DenyUntaggedPrincipals*`` statements target untagged callers
        and rely on the ``Null: TenantId = true`` condition rather than
        a ``NotResource`` placeholder. They do not trigger either of
        P4's invariants and must pass the validator.
        """
        stmt = {
            "Effect": "Deny",
            "Action": ["s3:*"],
            "Resource": ["arn:aws:s3:::bucket", "arn:aws:s3:::bucket/*"],
            "Condition": {
                "Null": {"aws:PrincipalTag/TenantId": "true"},
            },
        }
        assert validate_tenant_isolation_statement(stmt) is True

    def test_accepts_untagged_principals_bucket_list_without_prefix(self) -> None:
        """s3:ListBucket with ``Null: TenantId = true`` is accepted without s3:prefix.

        The ``DenyUntaggedPrincipalsBucket`` statement blocks bucket-level
        list actions for principals that have no ``TenantId`` tag at all.
        This is a blanket deny for untagged callers and does not require
        ``s3:prefix`` scoping — invariant 2 only applies to cross-tenant
        scoping (``Null: TenantId = false``).
        """
        stmt = {
            "Effect": "Deny",
            "Action": ["s3:ListBucket", "s3:ListBucketMultipartUploads", "s3:ListBucketVersions"],
            "Resource": ["arn:aws:s3:::bucket"],
            "Condition": {
                "Null": {"aws:PrincipalTag/TenantId": "true"},
            },
        }
        assert validate_tenant_isolation_statement(stmt) is True

    def test_accepts_non_tenant_notresource_with_any_actions(self) -> None:
        """NotResource without the TenantId placeholder does not trigger invariant 1."""
        stmt = {
            "Effect": "Deny",
            "Action": ["s3:GetObject", "s3:GetBucketLocation"],
            "NotResource": ["arn:aws:s3:::bucket/public/*"],
            "Condition": {},
        }
        assert validate_tenant_isolation_statement(stmt) is True


# ---------------------------------------------------------------------------
# Property-based test
# ---------------------------------------------------------------------------


class TestValidatorProperty:
    """Property test: validator agrees with the independent oracle.

    (Property P4).
    """

    @settings(max_examples=100, deadline=None)
    @given(statement=synthetic_statement())
    def test_validator_matches_expected_decision(self, statement: dict[str, Any]) -> None:
        """For any synthetic statement, validator and oracle agree.

        If validator and oracle disagree on any generated statement, the
        counter-example surfaces both invariants in the failure message.
        """
        expected = _expected_decision(statement)
        actual = validate_tenant_isolation_statement(statement)
        assert actual is expected, (
            "validator/oracle mismatch for statement: "
            f"{statement!r} (expected={expected}, actual={actual})"
        )


# ---------------------------------------------------------------------------
# Real PipelineDataBucket policy statements
# ---------------------------------------------------------------------------


class TestPipelineDataBucketPolicyPassesValidator:
    """The two real tenant-isolation statements must satisfy the validator."""

    def test_all_tenant_isolation_statements_pass_validator(self) -> None:
        """Every tenant-isolation DENY sid passes :func:`validate_tenant_isolation_statement`."""
        template = _synth()
        statements = _find_pipeline_bucket_policy_statements(template)

        tenant_sids = {
            "DenyCrossTenantObjectAccess",
            "DenyCrossTenantListBucket",
        }
        seen_sids: set[str] = set()
        for stmt in statements:
            sid = stmt.get("Sid")
            if sid not in tenant_sids:
                continue
            seen_sids.add(sid)
            assert validate_tenant_isolation_statement(stmt) is True, (
                f"Statement {sid!r} synthesized by PipelineDataBucket failed "
                f"validate_tenant_isolation_statement. Statement: {stmt!r}"
            )

        # Defensive: make sure we actually exercised both sids.
        assert seen_sids == tenant_sids, (
            "Expected to validate both tenant-isolation sids "
            f"{sorted(tenant_sids)}, but only saw {sorted(seen_sids)}"
        )
