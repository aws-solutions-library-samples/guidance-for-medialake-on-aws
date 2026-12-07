"""Agent Fabric deploy-config keys and constants.

The design fixes each key's type, default, per-environment value and validation,
and the SSM parameter constants. These tests pin both.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from config.defaults import get_code_defaults
from config.models.merged_models import AgentsSection, DeploymentSection
from config.models.yaml_models import EnvironmentConfig
from constants import ApiGateway, SSMPaths
from constants._services.agents import AgentsServiceConstants as A

_ENVIRONMENTS = Path(__file__).resolve().parents[2] / "config" / "environments"

_AGENT_DEFAULTS = {
    key: get_code_defaults()["agents"][key] for key in ("metadata_extraction", "analysis")
}


def _agents(**over) -> AgentsSection:
    return AgentsSection(**{**_AGENT_DEFAULTS, **over})


# --------------------------------------------------------------------- keys


def test_defaults_match_the_spec():
    a = _agents()
    assert (a.run_retention_days, a.session_retention_days) == (90, 90)
    # No run archive: runs land in main's invocation export.
    assert not hasattr(a, "run_cold_retention_days")
    assert a.record_run_content is True
    assert a.runtime_tracing_enabled is True
    assert a.live_check_fixtures_enabled is False


def test_code_defaults_carry_every_key():
    agents = get_code_defaults()["agents"]
    for key, value in {
        "run_retention_days": 90,
        "session_retention_days": 90,
        "record_run_content": True,
        "runtime_tracing_enabled": True,
        "live_check_fixtures_enabled": False,
    }.items():
        assert agents[key] == value, key


@pytest.mark.parametrize("days", [7, 90, 365])
def test_session_retention_in_bounds_is_accepted(days):
    assert _agents(session_retention_days=days, run_retention_days=1).session_retention_days == days


@pytest.mark.parametrize("days", [0, 6, 366])
def test_session_retention_outside_the_memory_bounds_is_refused_IC19(days):
    with pytest.raises(ValidationError):
        _agents(session_retention_days=days, run_retention_days=1)


@pytest.mark.parametrize("key", ["run_retention_days"])
def test_retention_below_one_is_refused(key):
    with pytest.raises(ValidationError):
        _agents(**{key: 0})


def test_run_retention_above_session_retention_names_both_keys():
    with pytest.raises(ValidationError) as exc:
        _agents(run_retention_days=120, session_retention_days=90)
    message = str(exc.value)
    assert "agents.run_retention_days" in message
    assert "agents.session_retention_days" in message


def test_unknown_agents_key_is_still_refused():
    with pytest.raises(ValidationError):
        _agents(not_a_key=True)


@pytest.mark.parametrize(
    ("env", "run_days"),
    [("dev", 30), ("euw", 30), ("prod", 90)],
)
def test_each_environment_file_sets_the_spec_values(env, run_days):
    agents = json.loads((_ENVIRONMENTS / env / "config.json").read_text())["agents"]
    assert agents["run_retention_days"] == run_days
    assert agents["session_retention_days"] == 90
    assert "run_cold_retention_days" not in agents
    assert agents["record_run_content"] is True
    assert agents["runtime_tracing_enabled"] is True
    _agents(**{k: v for k, v in agents.items() if k in AgentsSection.model_fields})


@pytest.mark.parametrize("env", ["dev", "euw", "prod"])
def test_no_committed_file_turns_the_fixtures_on(env):
    agents = json.loads((_ENVIRONMENTS / env / "config.json").read_text()).get("agents", {})
    assert "live_check_fixtures_enabled" not in agents


def _env_config(**over) -> EnvironmentConfig:
    return EnvironmentConfig(
        account_id="123456789012",
        aws_region="us-east-1",
        cognito={
            "initial_user": {"email": "admin@example.com", "first_name": "A", "last_name": "B"}
        },
        **over,
    )


def test_local_fixture_switch_and_alarm_email_parse():
    env = _env_config(agents_live_check_fixtures_enabled=True, alarm_email="ops@example.com")
    assert env.agents_live_check_fixtures_enabled is True
    assert env.alarm_email == "ops@example.com"
    assert _env_config().alarm_email is None
    assert _env_config(alarm_email="").alarm_email is None


@pytest.mark.parametrize(
    "bad", ["no-at-sign", "a@b", "@example.com", "a@@example.com", "a@example..com"]
)
def test_alarm_email_shape_is_checked(bad):
    with pytest.raises(ValidationError):
        _env_config(alarm_email=bad)


def test_merged_deployment_section_accepts_alarm_email():
    base = {"resource_prefix": "m2", "environment": "dev"}
    assert DeploymentSection(**base, alarm_email="ops@example.com").alarm_email == "ops@example.com"
    assert DeploymentSection(**base).alarm_email is None


# ---------------------------------------------------------------- constants


def test_fabric_constants_are_pinned():
    assert A.RUNTIME_ENDPOINT_NAME == "live"
    assert A.DELEGATION_DEADLINE_CAP_SECONDS == 840
    assert A.RUN_STORE_PRESIGN_SECONDS == 300
    assert A.RUN_TOMBSTONE_TTL_DAYS == 365
    assert A.TENANT_ERASED_MARKER_TTL_DAYS == 7
    assert A.OAUTH_ATTEMPT_TTL_SECONDS == 86_400
    assert A.METRIC_NAMESPACE == "MediaLake/Agents"
    assert A.LIVE_CHECK_FIXTURE_RESERVED_CONCURRENCY == 2
    assert A.RUN_INDEX_NAME == "GSI3"
    assert A.RUN_ARCHIVE_PURPOSE == "runs"


def test_t43_timings_are_the_built_values():
    assert A.RUNTIME_START_TIMEOUT_SECONDS == 120
    assert A.ACTION_OUTCOME_GRACE_SECONDS == 900
    assert A.RECONCILIATION_GRACE_SECONDS == 86_400
    assert A.SERVER_VALIDATION_TIMEOUT_SECONDS == 600


def test_consumer_queue_names():
    assert (
        A.QUEUE_OUTBOX_RELAY,
        A.QUEUE_COST_FACT_ARCHIVER_IN,
        A.QUEUE_RUN_ARCHIVER,
        A.QUEUE_DEPROVISION_FINAL_PASS,
    ) == ("outbox-relay", "cost-fact-archiver-in", "run-archiver", "deprovision-final-pass")


def test_api_gateway_constants():
    assert ApiGateway.EXECUTION_LOG_RETENTION_DAYS == 90
    # The agents untraced pairs went with the explicit agents tree (2026-11-12):
    # /agents/{proxy+} keeps the stage default.
    assert not hasattr(ApiGateway, "NO_DATA_TRACE_PATH_METHODS")


def test_ssm_paths():
    assert SSMPaths.workflow_runtime_arn("m2", "dev") == "/m2/dev/agents/workflow-runtime-arn"
    assert (
        SSMPaths.agents_live_check_fixtures_enabled("m2", "dev")
        == "/m2/dev/agents/live-check/fixtures-enabled"
    )
    for path in (
        SSMPaths.agents_run_store_bucket_name("m2", "dev"),
        SSMPaths.agents_run_store_bucket_arn("m2", "dev"),
        SSMPaths.agents_client_id("m2", "dev", "runtime"),
        SSMPaths.agents_client_secret_arn("m2", "dev", "gateway"),
        SSMPaths.agents_external_gateway_url("m2", "dev"),
        SSMPaths.agents_run_archive("m2", "dev", "table"),
        SSMPaths.agents_live_check("m2", "dev", "mcp-url"),
    ):
        assert path.startswith("/m2/dev/agents/"), path
