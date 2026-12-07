"""Stale definition writes cannot erase or revert a deployment.

``PipelineRepository.update()`` used to be a full-item Put of whatever copy the
caller had read. A PATCH that read the row before a deploy finished and wrote
after it erased the state machine ARN, manifest, Lambda ARNs and frozen
resource slug, and reset the status: the next deploy then built a second set of
resources and orphaned the live ones.

Two guards, each tested here on its own and together:

1. ``update()`` writes only the definition; deploy-owned attributes are never
   touched (``DEPLOY_OWNED_ATTRS``).
2. ``update()`` is conditioned on the ``version_token`` the copy was read with;
   a deploy that finished in between rotated it, so the stale write is refused.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import PIPELINES_TABLE, REGION, build_deploy_env
from tests.pipelines.test_resource_slug import (
    ORIGINAL_SLUG,
    PIPELINE,
    TENANT,
    _deploy,
    _function_names,
    _seed,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


def _raw_item() -> dict:
    table = boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)
    return table.get_item(Key={"PK": f"TENANT#{TENANT}", "SK": f"PIPELINE#{PIPELINE}"})["Item"]


def _deployed_fields(item: dict) -> dict:
    keys = ("status", "version_token", "state_machine_arn", "lambda_arns", "resource_manifest")
    return {k: item.get(k) for k in (*keys, "resource_slug")}


class TestStaleWriteAfterDeploy:
    """The race that orphaned resources: read before deploy, write after it."""

    def test_stale_rename_is_refused_and_deployment_survives(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            token = _seed(env.repo)
            stale = env.repo.get(TENANT, PIPELINE)  # the PATCH's read
            _deploy(env, token)  # deploy finishes meanwhile
            deployed = _deployed_fields(_raw_item())

            old = stale.name
            stale.name = "Renamed Mid Deploy"
            with pytest.raises(env.repo.ConditionalCheckFailed):
                env.repo.update(TENANT, stale, renamed_from=old)

            item = _raw_item()
            assert _deployed_fields(item) == deployed
            assert item["name"] == old
            # The rename history row was not written either (transaction).
            assert env.repo.get(TENANT, PIPELINE).name_revision == 1

    def test_reload_and_retry_renames_without_moving_resources(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, _seed(env.repo))
            functions = _function_names()

            fresh = env.repo.get(TENANT, PIPELINE)
            old = fresh.name
            fresh.name = "Renamed After Deploy"
            env.repo.update(TENANT, fresh, renamed_from=old)

            item = _raw_item()
            assert item["name"] == "Renamed After Deploy"
            assert item["status"] == "deployed"
            assert item["resource_slug"] == ORIGINAL_SLUG
            assert item["state_machine_arn"]
            assert _function_names() == functions


class TestDefinitionOnlyWrite:
    """Even a write whose token check passes leaves deploy-owned fields alone."""

    def test_in_memory_deploy_fields_are_not_written(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, _seed(env.repo))
            deployed = _deployed_fields(_raw_item())

            pipeline = env.repo.get(TENANT, PIPELINE)
            pipeline.description = "edited"
            # Garbage in every deploy-owned field of the in-memory copy.
            from domain.models import DeploymentStatus

            pipeline.status = DeploymentStatus.DRAFT
            pipeline.state_machine_arn = None
            pipeline.lambda_arns = {}
            pipeline.resource_manifest = None
            pipeline.resource_slug = "something-else"
            env.repo.update(TENANT, pipeline)

            item = _raw_item()
            assert item["description"] == "edited"
            assert _deployed_fields(item) == deployed

    def test_write_mid_deploy_leaves_the_finalized_record_intact(self) -> None:
        """Read AND written while the deploy is still running (token unchanged):
        the edit lands, and the deploy's later finalize is not undone by it."""
        with mock_aws():
            env = build_deploy_env(["send-email"])
            token = _seed(env.repo)

            real_finalize = env.repo.finalize_deployment

            def _edit_then_finalize(*args, **kwargs):
                mid = env.repo.get(TENANT, PIPELINE)  # status=provisioning
                mid.description = "edited mid-deploy"
                env.repo.update(TENANT, mid)
                return real_finalize(*args, **kwargs)

            with patch.object(env.repo, "finalize_deployment", side_effect=_edit_then_finalize):
                assert _deploy(env, token)["status"] == "deployed"

            item = _raw_item()
            assert item["description"] == "edited mid-deploy"
            assert item["status"] == "deployed"
            assert item["state_machine_arn"]
            assert item["resource_slug"] == ORIGINAL_SLUG

    def test_clearing_a_nullable_field_removes_it(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            pipeline = env.repo.get(TENANT, PIPELINE)
            pipeline.team_id = "team-1"
            env.repo.update(TENANT, pipeline)
            assert _raw_item()["team_id"] == "team-1"

            pipeline.team_id = None
            env.repo.update(TENANT, pipeline)
            assert "team_id" not in _raw_item()

    def test_sequential_updates_with_one_copy_keep_working(self) -> None:
        """update() does not rotate the token, so a caller can write twice."""
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            pipeline = env.repo.get(TENANT, PIPELINE)
            pipeline.description = "one"
            env.repo.update(TENANT, pipeline)
            pipeline.description = "two"
            env.repo.update(TENANT, pipeline)
            assert _raw_item()["description"] == "two"

    def test_new_version_token_is_compare_and_swap(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            first = env.repo.get(TENANT, PIPELINE)
            second = env.repo.get(TENANT, PIPELINE)

            new = uuid.uuid4().hex
            env.repo.update(TENANT, first, new_version_token=new)
            assert _raw_item()["version_token"] == new
            assert first.version_token == new

            with pytest.raises(env.repo.ConditionalCheckFailed):
                env.repo.update(TENANT, second, new_version_token=uuid.uuid4().hex)
            assert _raw_item()["version_token"] == new

    def test_missing_pipeline_still_raises_value_error(self) -> None:
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _seed(env.repo)
            pipeline = env.repo.get(TENANT, PIPELINE)
            pipeline.pipeline_id = "does-not-exist"
            with pytest.raises(ValueError, match="not found"):
                env.repo.update(TENANT, pipeline)


class TestEveryFieldIsClassified:
    def test_pipeline_fields_are_either_definition_or_deploy_owned(self) -> None:
        """A new Pipeline field must be placed on one side deliberately: left out,
        update() would silently never persist it (or, worse, someone adds a
        deploy field to the definition write)."""
        from domain.models import Pipeline
        from infra import repositories as r

        definition = set(r._DEFINITION_ATTRS) | set(r._NULLABLE_DEFINITION_ATTRS)
        # Written once at create, or maintained by update() itself / other paths.
        immutable_or_managed = {
            "pipeline_id",
            "tenant_id",
            "created_by",
            "created_at",
            "creator_principal_type",
            "updated_at",
            "name_revision",
            "previous_names",
            "execution_region",
            "execution_account_id",
            "satellite_id",
        }
        assert not definition & r.DEPLOY_OWNED_ATTRS
        unclassified = (
            set(Pipeline.model_fields) - definition - r.DEPLOY_OWNED_ATTRS - immutable_or_managed
        )
        assert not unclassified, f"classify these Pipeline fields: {sorted(unclassified)}"


class TestRouteConflicts:
    def test_toggle_reapplies_its_flag_on_a_fresh_read_after_a_conflict(self) -> None:
        """The ESM is already switched when the flag is written, so a conflict is
        retried against a fresh read rather than leaving the two disagreeing."""
        with mock_aws():
            env = build_deploy_env(["send-email"])
            _deploy(env, _seed(env.repo))

            import pipelines.api.routes.toggle_pipeline as tp

            real_update = env.repo.update
            calls = {"n": 0}

            def _deploy_lands_before_first_write(tenant_id, pipeline, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:  # a deploy finishes between read and write
                    env.repo.conditional_update_status(
                        tenant_id=TENANT,
                        pipeline_id=PIPELINE,
                        expected_token=_raw_item()["version_token"],
                        expected_status="deployed",
                        new_status="deployed",
                        new_version_token=uuid.uuid4().hex,
                    )
                return real_update(tenant_id, pipeline, **kwargs)

            ctx = MagicMock(tenant_id=TENANT, user_id="u-1")
            esm = MagicMock(status=tp.ToggleStatus.UPDATED, uuid="esm-1")
            with (
                patch.object(tp, "_get_repository", return_value=env.repo),
                patch.object(env.repo, "update", side_effect=_deploy_lands_before_first_write),
                patch.object(tp, "get_current_context", return_value=ctx),
                patch.object(tp, "authorize"),
                patch.object(tp, "_resolve_trigger_target", return_value=("q", "fn")),
                patch.object(tp, "_get_lambda_client"),
                patch.object(tp, "set_event_source_enabled", return_value=esm),
            ):
                response = tp._toggle(PIPELINE, enabled=True)

            assert calls["n"] == 2
            assert getattr(response, "status_code", None) == 200
            item = _raw_item()
            assert item["active"] is True
            assert item["state_machine_arn"]
            assert item["status"] == "deployed"
