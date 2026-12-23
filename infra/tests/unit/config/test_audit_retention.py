"""Per-environment audit retention (``audit`` in the environment config).

How long audit is kept is a compliance choice per deployment, so it is
configuration rather than code: the DynamoDB record lifetime (TTL), the
searchable activity-events index lifetime (ISM), and whether a deleted tenant's
audit is erased or retained. An environment that omits the block keeps the
shipped lifetimes.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import AuditSection
from constants import OpenSearch as OsConst


def _section(**overrides) -> AuditSection:
    """The existing audit section's required log-retention fields plus overrides."""
    return AuditSection(
        cloudtrail_retention_days=90,
        cloudwatch_logs_retention_days=30,
        s3_access_logs_retention_days=90,
        **overrides,
    )


def _delete_age(policy: dict) -> int:
    for state in policy["policy"]["states"]:
        for transition in state.get("transitions", []):
            if transition.get("state_name") == "delete":
                return int(transition["conditions"]["min_index_age"].removesuffix("d"))
    raise AssertionError("no delete transition in the policy")


def _rollover_age(policy: dict) -> int:
    hot = next(s for s in policy["policy"]["states"] if s["name"] == "hot")
    return int(hot["actions"][0]["rollover"]["min_index_age"].removesuffix("d"))


class TestDefaults:
    def test_defaults_are_the_shipped_lifetimes(self):
        config = _section()
        assert config.record_retention_days == OsConst.AUDIT_RECORD_DEFAULT_RETENTION_DAYS == 30
        assert config.index_hot_days == OsConst.ACTIVITY_EVENTS_DEFAULT_HOT_DAYS == 7
        assert config.index_retention_days == OsConst.ACTIVITY_EVENTS_DEFAULT_TOTAL_DAYS == 30
        assert config.tenant_deletion == "erase"

    def test_the_default_policy_constant_matches_the_builder(self):
        """Callers still reading ACTIVITY_EVENTS_ISM_POLICY_BODY get the default policy."""
        assert (
            OsConst.activity_events_ism_policy_body(hot_days=7, total_days=30)
            == OsConst.ACTIVITY_EVENTS_ISM_POLICY_BODY
        )

    def test_existing_environment_configs_still_validate(self):
        """Environments that set only the log-retention fields keep today's audit lifetimes."""
        import json  # noqa: PLC0415
        from pathlib import Path  # noqa: PLC0415

        root = Path(__file__).resolve().parents[3]
        for path in [
            root / "base-config.json",
            *sorted((root / "config/environments").glob("*/config.json")),
        ]:
            audit = json.loads(path.read_text()).get("audit")
            if audit is None:
                continue
            section = AuditSection(**audit)
            assert section.index_retention_days > section.index_hot_days, path


class TestConfiguredValues:
    @pytest.mark.parametrize("total", [365, 2555, 3650])
    def test_long_retention_reaches_the_ism_policy(self, total):
        config = _section(index_hot_days=30, index_retention_days=total)
        policy = OsConst.activity_events_ism_policy_body(
            hot_days=config.index_hot_days, total_days=config.index_retention_days
        )
        assert _rollover_age(policy) == 30
        assert _delete_age(policy) == total

    def test_an_inverted_index_window_is_refused(self):
        with pytest.raises(ValidationError, match="live write index"):
            _section(index_hot_days=90, index_retention_days=60)
        with pytest.raises(ValueError, match="must exceed"):
            OsConst.activity_events_ism_policy_body(hot_days=30, total_days=30)

    def test_only_known_tenant_deletion_modes(self):
        assert _section(tenant_deletion="retain").tenant_deletion == "retain"
        with pytest.raises(ValidationError):
            _section(tenant_deletion="archive")


class TestStackWiring:
    def _variables(self, **props) -> list[dict]:
        from tests.stacks.test_audit_service_stack import _create_stack  # noqa: PLC0415

        template = _create_stack(**props)
        return [
            fn["Properties"].get("Environment", {}).get("Variables", {})
            for fn in template.find_resources("AWS::Lambda::Function").values()
        ]

    def test_record_retention_and_erasure_mode_reach_the_workers(self):
        variables = self._variables(record_retention_days=2555, tenant_deletion="retain")
        retention = {
            v["AUDIT_DYNAMO_RETENTION_DAYS"]
            for v in variables
            if "AUDIT_DYNAMO_RETENTION_DAYS" in v
        }
        modes = {v["AUDIT_ERASURE_MODE"] for v in variables if "AUDIT_ERASURE_MODE" in v}
        assert retention == {"2555"}
        assert modes == {"retain"}

    def test_defaults_reach_the_workers(self):
        variables = self._variables()
        assert {
            v["AUDIT_DYNAMO_RETENTION_DAYS"]
            for v in variables
            if "AUDIT_DYNAMO_RETENTION_DAYS" in v
        } == {"30"}
