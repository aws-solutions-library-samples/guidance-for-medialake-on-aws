# ruff: noqa: F811 — `harness` is a fixture imported from the publisher suite
"""A standalone resource publishes the models it needs, and hydrated content needs none.

Publish copies ``model_requirements`` onto the release record (what the plan loader
reads) and into the published manifest. Content marked ``hydration.auto`` is installed
at deploy inside a few minutes per entry, which no model install fits, so publish refuses
it when it — or, for a package, any member it resolves — declares a model.
"""

from __future__ import annotations

import copy

import pytest

from templates.domain.errors import InvalidManifestError
from templates.domain.manifests import parse_source_manifest
from templates.domain.models import StandaloneResourceRecord
from templates.domain.validation import validate_hydration_declaration
from tests._support.node_manifests import make_release

from .test_publisher import (  # noqa: F401 — harness is a fixture
    _AVAILABLE,
    _package,
    _seed_releases,
    _standalone,
    harness,
)

_MODEL = {"model_id": "whisper-small-onnx", "version_range": ">=1.0.0 <2.0.0"}
_BODY = b"name: prompt\nlimit: ${max_words}\n"


def _with_models(*, auto: bool = False) -> dict:
    data = _standalone()
    data["spec"]["model_requirements"] = [dict(_MODEL)]
    if auto:
        data["spec"]["hydration"] = {"auto": True}
    return data


def test_publish_copies_the_models_onto_the_release_and_the_manifest(harness) -> None:
    record = harness.publisher.publish_standalone_resource(
        parse_source_manifest(_with_models()), _BODY, release=make_release()
    )
    assert [m.model_dump() for m in record.model_requirements] == [_MODEL]
    stored = harness.repo.get_standalone_release("review-system-prompt", "3.1.2")
    assert [m.model_id for m in stored.model_requirements] == ["whisper-small-onnx"]
    manifest = harness.store.get_json(
        harness.store.resource_manifest_key("review-system-prompt", "3.1.2")
    )
    assert manifest["spec"]["model_requirements"] == [_MODEL]


def test_an_auto_hydrated_resource_that_needs_a_model_is_refused(harness) -> None:
    with pytest.raises(InvalidManifestError, match="whisper-small-onnx"):
        harness.publisher.publish_standalone_resource(
            parse_source_manifest(_with_models(auto=True)), _BODY, release=make_release()
        )
    assert harness.repo.get_standalone_release("review-system-prompt", "3.1.2") is None


def test_an_auto_hydrated_package_whose_member_needs_a_model_is_refused(harness) -> None:
    _seed_releases(harness)
    record = harness.repo.get_standalone_release("sports-review-main-pipeline", "1.5.9")
    harness.repo.put_standalone_release(
        StandaloneResourceRecord(
            **{
                **record.model_dump(),
                "resource_version": "1.5.10",
                "model_requirements": [_MODEL],
            }
        )
    )
    data = copy.deepcopy(_package())
    data["spec"]["hydration"] = {"auto": True}
    data["spec"]["node_requirements"] = []
    available = {**_AVAILABLE, "sports-review-main-pipeline": {"1.5.0", "1.5.9", "1.5.10"}}
    with pytest.raises(InvalidManifestError, match="sports-review-main-pipeline@1.5.10"):
        harness.publisher.publish_package(
            parse_source_manifest(data),
            version="1.2.0",
            available_resources=available,
            release=make_release(),
        )


def test_a_package_list_on_hydrated_content_is_refused_too() -> None:
    from templates.domain.manifests import HydrationDecl, ModelRequirementDecl

    with pytest.raises(InvalidManifestError, match="takes longer than deploy-time"):
        validate_hydration_declaration(
            hydration=HydrationDecl(auto=True),
            node_requirements=(),
            variables=(),
            ref="package 'p'",
            model_requirements=[ModelRequirementDecl(**_MODEL)],
        )


def test_content_that_is_not_hydrated_may_need_models() -> None:
    from templates.domain.manifests import HydrationDecl, ModelRequirementDecl

    validate_hydration_declaration(
        hydration=HydrationDecl(auto=False),
        node_requirements=(),
        variables=(),
        ref="resource 'r'",
        model_requirements=[ModelRequirementDecl(**_MODEL)],
    )
