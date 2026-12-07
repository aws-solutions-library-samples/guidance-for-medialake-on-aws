"""Case-insensitive pipeline name uniqueness.

GSI2SK is ``pipeline_name_key(name)`` — normalized and case-folded — so names
that differ only by case or spacing collide within a tenant, while the display
name keeps the casing the user typed.
"""

from __future__ import annotations

import boto3
import pytest

try:
    from moto import mock_aws

    HAS_MOTO = True
except ImportError:
    HAS_MOTO = False
    mock_aws = None

from tests.pipelines._deploy_env import (
    PIPELINES_TABLE,
    REGION,
    build_deploy_env,
    make_action_node,
    make_pipeline,
)

pytestmark = pytest.mark.skipif(not HAS_MOTO, reason="moto not installed")


TENANT = "tenant-a"


def _table():
    return boto3.resource("dynamodb", region_name=REGION).Table(PIPELINES_TABLE)


def _create(repo, pipeline_id: str, name: str, tenant: str = TENANT):
    pipeline = make_pipeline(
        pipeline_id,
        tenant,
        status="draft",
        version_token=f"tok-{pipeline_id}",
        nodes=[make_action_node("n_a", alias="a")],
    )
    pipeline.name = name
    repo.create(tenant, pipeline)
    return pipeline


def _gsi2sk(pipeline_id: str, tenant: str = TENANT) -> str:
    key = {"PK": f"TENANT#{tenant}", "SK": f"PIPELINE#{pipeline_id}"}
    return _table().get_item(Key=key)["Item"]["GSI2SK"]


class TestPipelineNameKey:
    @pytest.mark.parametrize(
        ("a", "b"),
        [
            ("My Pipeline", "my pipeline"),
            ("My Pipeline", "  MY   PIPELINE "),
            ("Straße", "STRASSE"),
            ("Cafe\u0301", "CAFÉ"),  # decomposed vs composed, and case
        ],
    )
    def test_variants_share_a_key(self, a, b):
        from domain.pipeline_name import pipeline_name_key

        assert pipeline_name_key(a) == pipeline_name_key(b)

    def test_different_names_differ(self):
        from domain.pipeline_name import pipeline_name_key

        assert pipeline_name_key("My Pipeline") != pipeline_name_key("My Pipeline 2")


class TestCaseInsensitiveUniqueness:
    def test_case_variant_is_taken_and_display_case_is_kept(self) -> None:
        with mock_aws():
            env = build_deploy_env([])
            _create(env.repo, "p-1", "My Pipeline")

            assert env.repo.check_name_unique(TENANT, "my pipeline") is False
            assert env.repo.check_name_unique(TENANT, " MY  PIPELINE ") is False
            assert env.repo.check_name_unique(TENANT, "My Pipeline 2") is True
            assert env.repo.get(TENANT, "p-1").name == "My Pipeline"
            assert _gsi2sk("p-1") == "my pipeline"

    def test_other_tenants_are_unaffected(self) -> None:
        with mock_aws():
            env = build_deploy_env([])
            _create(env.repo, "p-1", "My Pipeline")
            assert env.repo.check_name_unique("tenant-b", "my pipeline") is True

    def test_a_pipeline_may_change_the_case_of_its_own_name(self) -> None:
        with mock_aws():
            env = build_deploy_env([])
            _create(env.repo, "p-1", "My Pipeline")
            assert env.repo.check_name_unique(TENANT, "MY PIPELINE", exclude_pipeline_id="p-1")
            _create(env.repo, "p-2", "Other")
            assert not env.repo.check_name_unique(TENANT, "my pipeline", exclude_pipeline_id="p-2")

    def test_rename_rewrites_the_key(self) -> None:
        with mock_aws():
            env = build_deploy_env([])
            _create(env.repo, "p-1", "My Pipeline")
            pipeline = env.repo.get(TENANT, "p-1")
            pipeline.name = "Renamed Pipeline"
            env.repo.update(TENANT, pipeline, renamed_from="My Pipeline")
            assert _gsi2sk("p-1") == "renamed pipeline"
            assert env.repo.check_name_unique(TENANT, "my pipeline") is True
            assert env.repo.check_name_unique(TENANT, "RENAMED pipeline") is False
