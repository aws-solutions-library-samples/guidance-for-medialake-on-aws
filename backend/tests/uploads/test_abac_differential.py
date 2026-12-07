"""Differential ABAC tests for per-target upload authorization.

The prior evidence for upload ABAC was a TEMPORAL check against a single user and
a single connector: 403 before a grant, 200 after. That shows the allow-list is
consulted. It does NOT show the decision DISCRIMINATES -- neither between
principals nor between targets -- which is exactly what breaks if the allow-list
is resolved against the wrong resource id, or if a cache entry is reused across
targets.

These tests pin the discrimination INPUTS: the attributes the authorizer resolves
and hands to AVP for a given (tenant, entity_type, resource_id). They deliberately
do not evaluate Cedar itself -- no Cedar engine is available locally, and
reimplementing Cedar semantics in a test would prove nothing about the real
engine. The Cedar half is covered by a policy-text guardrail
(test_upload_policy_requires_principal_membership) plus deployed validation.

Read together with UploadTargetAccessPolicy, which permits by the target's
``upload_access`` mode: ``open`` (the default: no access row) lets anyone in the
tenant upload (uploads:create is checked at the edge); ``restricted`` only the
users and teams in the allow-lists; ``closed`` nobody. So under ``restricted``
a list that omits the caller means that caller cannot be permitted.
"""

from __future__ import annotations

import importlib
import os
import pathlib
import sys

import boto3
import pytest
from moto import mock_aws

os.environ["AWS_DEFAULT_REGION"] = os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"
os.environ["AWS_REGION"] = os.environ.get("AWS_REGION") or "us-east-1"

ALIASES_TABLE = "test-upload-aliases-abac"
CONNECTORS_TABLE = "test-connectors-abac"
TENANT = "t-1"
OTHER_TENANT = "t-2"

USER_GRANTED = "u-granted"
USER_OUTSIDER = "u-outsider"
TEAM_GRANTED = "team-alpha"

CONNECTOR_GRANTED = "c-granted"
CONNECTOR_UNGRANTED = "c-ungranted"


@pytest.fixture
def abac_env():
    """Real grants repository + real declared-entity resolver over moto."""
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        for name in (ALIASES_TABLE, CONNECTORS_TABLE):
            ddb.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                    {"AttributeName": "GSI1PK", "AttributeType": "S"},
                    {"AttributeName": "GSI1SK", "AttributeType": "S"},
                ],
                GlobalSecondaryIndexes=[
                    {
                        "IndexName": "resource-index",
                        "KeySchema": [
                            {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                            {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                        ],
                        "Projection": {"ProjectionType": "ALL"},
                    }
                ],
                BillingMode="PAY_PER_REQUEST",
            )

        os.environ["UPLOAD_ALIASES_TABLE"] = ALIASES_TABLE
        os.environ["CONNECTOR_TABLE"] = CONNECTORS_TABLE
        os.environ["CONNECTORS_TABLE"] = CONNECTORS_TABLE

        import uploads.grants as grants_mod

        importlib.reload(grants_mod)

        # The authorizer package is loaded by path (it is a Lambda bundle root,
        # not an installed package).
        authorizer_dir = (
            pathlib.Path(__file__).resolve().parents[2] / "src" / "auth" / "custom_authorizer"
        )
        if str(authorizer_dir) not in sys.path:
            sys.path.insert(0, str(authorizer_dir))
        import resource_attributes as ra_mod

        importlib.reload(ra_mod)

        # The ALLOWLIST rows the resolver reads live in the aliases table for
        # aliases and, for connectors, on the connector record itself -- point the
        # spec's env var at our moto tables.
        yield grants_mod, ra_mod

        for key in ("UPLOAD_ALIASES_TABLE", "CONNECTOR_TABLE", "CONNECTORS_TABLE"):
            os.environ.pop(key, None)


def _resolve(ra_mod, entity_type: str, resource_id: str, tenant: str = TENANT):
    """Resolve declared-entity attributes with a cold cache each time."""
    ra_mod.RESOLVER._l1_clear() if hasattr(ra_mod.RESOLVER, "_l1_clear") else None
    return ra_mod.resolve_declared_entity(
        entity_type=entity_type,
        resource_id=resource_id,
        claim_tenant_id=tenant,
    )


class TestPerTargetDiscrimination:
    """The SAME caller must not inherit one target's grant on another target."""

    def test_grant_on_one_alias_does_not_authorize_another(self, abac_env):
        grants_mod, ra_mod = abac_env
        import uploads.aliases as aliases_mod

        importlib.reload(aliases_mod)

        granted = aliases_mod.create_alias(
            ALIASES_TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="in/",
            display_name="Granted",
            created_by="admin",
        )
        ungranted = aliases_mod.create_alias(
            ALIASES_TABLE,
            tenant_id=TENANT,
            connector_id="c-1",
            destination_prefix="other/",
            display_name="Ungranted",
            created_by="admin",
        )

        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id=granted["aliasId"],
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )

        allowed_granted = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id=granted["aliasId"],
        )
        allowed_other = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id=ungranted["aliasId"],
        )

        assert USER_GRANTED in allowed_granted["users"]
        # The load-bearing assertion: the ungranted target resolves to an EMPTY
        # allow-list, so `resource has upload_allowed_users` is false there and
        # no permit can fire for the same caller.
        assert allowed_other == {"users": [], "teams": []}

    def test_outsider_is_absent_from_a_granted_target(self, abac_env):
        """Per-principal discrimination: the list names the grantee only."""
        grants_mod, _ = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )
        allowed = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
        )
        assert USER_GRANTED in allowed["users"]
        assert USER_OUTSIDER not in allowed["users"]

    def test_resource_type_does_not_cross(self, abac_env):
        """A connector grant must not authorize the alias of the same id."""
        grants_mod, _ = abac_env
        shared_id = "same-id"
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=shared_id,
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )
        as_alias = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id=shared_id,
        )
        assert as_alias == {"users": [], "teams": []}

    def test_grant_does_not_leak_across_tenants(self, abac_env):
        grants_mod, _ = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )
        other = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=OTHER_TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
        )
        assert other == {"users": [], "teams": []}


class TestRevocationLeavesNoPermit:
    def test_last_revoke_yields_an_empty_allow_list(self, abac_env):
        """Empty lists mean the `resource has ...` guards fail -> deny."""
        grants_mod, _ = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )
        grants_mod.revoke_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
        )
        allowed = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
        )
        assert allowed == {"users": [], "teams": []}


class TestTeamGrantPath:
    """The team branch of the permit was never exercised end to end."""

    def test_team_grant_lands_in_the_team_list_only(self, abac_env):
        grants_mod, _ = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="team",
            principal_id=TEAM_GRANTED,
            granted_by="admin",
        )
        allowed = grants_mod.resolve_allowed_principals(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
        )
        assert allowed["teams"] == [TEAM_GRANTED]
        # A team grant must NOT put the team into the user list: the two branches
        # of the permit type them differently (User vs Group entities), so a
        # mis-filed value would be compared against the wrong entity type and
        # never match.
        assert allowed["users"] == []


class TestAuthorizerReadsTheGrantItWrote:
    """The decision path, not just the repository.

    The authorizer resolves the ALLOWLIST row itself, using a key template that
    lives in a DIFFERENT package from the writer:

      writer  uploads/grants.py::_allowlist_key
      reader  auth/custom_authorizer/resource_attributes.py::_ENTITY_SPECS

    Nothing but these tests couples them, so a rename on either side would
    silently deny every upload (or, worse, resolve the wrong row).
    """

    def test_key_templates_agree_across_packages(self, abac_env):
        grants_mod, ra_mod = abac_env
        for resource_type, entity_type in (("connector", "Connector"), ("alias", "UploadAlias")):
            written = grants_mod._allowlist_key(TENANT, resource_type, "rid-1")
            spec = ra_mod._ENTITY_SPECS[entity_type]
            read = {
                "PK": spec.pk_template.format(tenant=TENANT, rid="rid-1"),
                "SK": spec.sk_template.format(tenant=TENANT, rid="rid-1"),
            }
            assert written == read, (
                f"{entity_type}: the authorizer reads {read} but grants write "
                f"{written} — every upload to this target type would be denied"
            )

    def test_resolver_sees_the_grantee_and_only_the_granted_target(self, abac_env):
        grants_mod, ra_mod = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )

        granted = _resolve(ra_mod, "Connector", CONNECTOR_GRANTED)
        assert granted.status == ra_mod.FetchStatus.RESOLVED
        assert USER_GRANTED in granted.upload_allowed_users
        assert USER_OUTSIDER not in granted.upload_allowed_users

        # The same caller against an UNGRANTED connector: the row does not exist,
        # so no allow-list is produced and UploadTargetAccessPolicy cannot fire.
        other = _resolve(ra_mod, "Connector", CONNECTOR_UNGRANTED)
        assert not other.upload_allowed_users
        assert not other.upload_allowed_teams

    def test_resolver_does_not_serve_one_target_from_anothers_cache_entry(self, abac_env):
        """Cache keys are per-resource; a warm entry must not bleed across ids."""
        grants_mod, ra_mod = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )
        # Warm the granted target first, then read the ungranted one.
        warm = ra_mod.resolve_declared_entity(
            entity_type="Connector",
            resource_id=CONNECTOR_GRANTED,
            claim_tenant_id=TENANT,
        )
        assert USER_GRANTED in warm.upload_allowed_users

        cold = ra_mod.resolve_declared_entity(
            entity_type="Connector",
            resource_id=CONNECTOR_UNGRANTED,
            claim_tenant_id=TENANT,
        )
        assert USER_GRANTED not in cold.upload_allowed_users

    def test_cached_value_round_trips_as_UPLOAD_lists(self, abac_env):
        """Guards a naming trap in the resolver.

        The declared-entity path stores upload allow-lists in the cache value's
        ``shared_with_users``/``shared_with_teams`` slots and reads them back as
        ``upload_allowed_*``. That is self-consistent today (the sharing path uses
        a different cache-key prefix), but the field names invite a refactor that
        would cross SHARING with UPLOAD permission -- turning "shared with me"
        into "may upload here". Pin the round-trip.
        """
        grants_mod, ra_mod = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="alias",
            resource_id="a-cache",
            principal_type="user",
            principal_id=USER_GRANTED,
            granted_by="admin",
        )
        first = ra_mod.resolve_declared_entity(
            entity_type="UploadAlias", resource_id="a-cache", claim_tenant_id=TENANT
        )
        second = ra_mod.resolve_declared_entity(  # served from L1
            entity_type="UploadAlias", resource_id="a-cache", claim_tenant_id=TENANT
        )
        assert first.upload_allowed_users == [USER_GRANTED]
        assert second.upload_allowed_users == [USER_GRANTED], (
            "the cache-hit path lost or crossed the upload allow-list"
        )


class TestAccessModes:
    """The resolver hands AVP the target's mode; no row means open."""

    def _set(self, grants_mod, mode, rid=CONNECTOR_GRANTED, tenant=TENANT):
        grants_mod.set_upload_access(
            ALIASES_TABLE,
            tenant_id=tenant,
            resource_type="connector",
            resource_id=rid,
            mode=mode,
            set_by="admin",
        )

    def test_a_target_with_no_row_is_open_in_the_callers_tenant(self, abac_env):
        _, ra_mod = abac_env
        outcome = _resolve(ra_mod, "Connector", CONNECTOR_UNGRANTED)
        assert outcome.status == ra_mod.FetchStatus.RESOLVED
        assert outcome.upload_access == "open"
        assert outcome.tenant_id == TENANT

    def test_a_grant_alone_does_not_restrict(self, abac_env):
        """Granting someone is not a restriction; the admin chooses the mode."""
        grants_mod, ra_mod = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="user",
            principal_id=USER_GRANTED,
        )
        assert _resolve(ra_mod, "Connector", CONNECTOR_GRANTED).upload_access == "open"

    @pytest.mark.parametrize("mode", ["restricted", "closed", "open"])
    def test_the_mode_set_by_an_admin_reaches_avp(self, abac_env, mode):
        grants_mod, ra_mod = abac_env
        self._set(grants_mod, mode)
        outcome = _resolve(ra_mod, "Connector", CONNECTOR_GRANTED)
        assert outcome.status == ra_mod.FetchStatus.RESOLVED
        assert outcome.upload_access == mode

    def test_restricting_keeps_the_allow_lists(self, abac_env):
        grants_mod, ra_mod = abac_env
        grants_mod.grant_upload(
            ALIASES_TABLE,
            tenant_id=TENANT,
            resource_type="connector",
            resource_id=CONNECTOR_GRANTED,
            principal_type="team",
            principal_id=TEAM_GRANTED,
        )
        self._set(grants_mod, "restricted")
        outcome = _resolve(ra_mod, "Connector", CONNECTOR_GRANTED)
        assert outcome.upload_access == "restricted"
        assert outcome.upload_allowed_teams == [TEAM_GRANTED]

    def test_a_corrupt_mode_fails_closed(self, abac_env):
        _, ra_mod = abac_env
        boto3.resource("dynamodb", region_name="us-east-1").Table(ALIASES_TABLE).put_item(
            Item={
                "PK": f"TENANT#{TENANT}#UPLOAD_TARGET#CONNECTOR#{CONNECTOR_GRANTED}",
                "SK": "ALLOWLIST",
                "tenantId": TENANT,
                "uploadAccess": "everyone",
            }
        )
        assert _resolve(ra_mod, "Connector", CONNECTOR_GRANTED).is_deny

    def test_another_tenants_closed_mode_does_not_apply(self, abac_env):
        grants_mod, ra_mod = abac_env
        self._set(grants_mod, "closed", tenant=OTHER_TENANT)
        assert _resolve(ra_mod, "Connector", CONNECTOR_GRANTED).upload_access == "open"

    def test_set_upload_access_rejects_unknown_modes(self, abac_env):
        grants_mod, _ = abac_env
        with pytest.raises(ValueError):
            self._set(grants_mod, "everyone")
