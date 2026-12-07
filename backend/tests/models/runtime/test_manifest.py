"""ModelPackage manifest: the MOSS happy path and every refusal."""

from __future__ import annotations

from typing import Any, get_args

import pytest

from models.runtime.driver_registry import DriverRegistry
from models.runtime.errors import ErrorCode, ManifestError
from models.runtime.manifest import (
    ALLOWED_LICENSES,
    FORBIDDEN_KEYS,
    License,
    load_model_package,
    parse_model_package,
)

SHA = "a" * 64
COMMIT = "704aa4a9c304e8520be88901e0d1960158ef5b15"


def _codes(exc: pytest.ExceptionInfo[ManifestError]) -> set[ErrorCode]:
    return set(exc.value.codes)


def _refused(data: dict[str, Any], registry: DriverRegistry) -> ManifestError:
    with pytest.raises(ManifestError) as exc:
        load_model_package(data, registry)
    return exc.value


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_moss_manifest_validates_against_the_real_registry(moss, real_registry) -> None:
    validated = load_model_package(moss, real_registry)
    pkg = validated.package
    assert pkg.metadata.model_id == "moss-transcribe-diarize-0-9b"
    assert pkg.metadata.source.revision == COMMIT
    assert pkg.default_variant == "default"
    assert len(pkg.spec.weights) == 16
    safetensors = next(w for w in pkg.spec.weights if w.path.endswith(".safetensors"))
    assert safetensors.size == 1817113576
    assert {s.file for s in pkg.spec.serving_code} == {
        "configuration_moss_transcribe_diarize.py",
        "modeling_moss_transcribe_diarize.py",
        "processing_moss_transcribe_diarize.py",
    }
    [driver] = validated.drivers
    assert driver.entry.label == "sagemaker-async@1.0.0"
    assert driver.image_keys == (("sagemaker-serving-v1", "amd64"),)


def test_a_planned_driver_can_be_referenced(moss, real_registry) -> None:
    moss["spec"]["runtime"]["drivers"].append(
        {
            "driver": "lambda-container",
            "driver_version": "1.0.0",
            "image_contract": "lambda-runtime-v1",
            "architectures": ["arm64"],
            "config": {"memory_mb": 4096, "timeout_seconds": 600, "architecture": "arm64"},
        }
    )
    moss["spec"]["images"].append(
        {"contract": "lambda-runtime-v1", "architecture": "arm64", "uri": f"repo/x@sha256:{SHA}"}
    )
    validated = load_model_package(moss, real_registry)
    assert [d.entry.id for d in validated.drivers] == ["sagemaker-async", "lambda-container"]


def test_allowed_licenses_are_the_license_literal() -> None:
    """The closed license set and the manifest's ``License`` literal must not drift."""
    assert set(get_args(License)) == ALLOWED_LICENSES


# ---------------------------------------------------------------------------
# refusals — shape pass
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "image",
    [
        {
            "contract": "sagemaker-serving-v1",
            "architecture": "amd64",
            "ref": "extensions/images/x/latest",
        },
        {"contract": "sagemaker-serving-v1", "architecture": "amd64", "uri": "repo/serving:1.0.1"},
        {"contract": "sagemaker-serving-v1", "architecture": "amd64"},
        {
            "contract": "sagemaker-serving-v1",
            "architecture": "amd64",
            "ref": "extensions/images/x/1.0.0",
            "uri": f"repo/x@sha256:{SHA}",
        },
    ],
    ids=["ref-not-a-version", "uri-tag-not-digest", "neither", "both"],
)
def test_unpinned_image_is_refused(moss, image) -> None:
    moss["spec"]["images"] = [image]
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.IMAGE_UNPINNED in _codes(exc)


def test_unpinned_source_revision_is_refused(moss) -> None:
    moss["metadata"]["source"]["revision"] = "main"
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.REVISION_UNPINNED in _codes(exc)


def test_hub_url_at_a_branch_is_refused(moss) -> None:
    moss["spec"]["weights"][0]["upstream"]["url"] = (
        "https://huggingface.co/OpenMOSS-Team/MOSS-Transcribe-Diarize/resolve/main/added_tokens.json"
    )
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.REVISION_UNPINNED in _codes(exc)


def test_hub_url_at_another_commit_of_the_source_repo_is_refused(moss) -> None:
    url = moss["spec"]["weights"][0]["upstream"]["url"]
    moss["spec"]["weights"][0]["upstream"]["url"] = url.replace(COMMIT, "b" * 40)
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.REVISION_UNPINNED in _codes(exc)


def test_s3_upstream_without_a_version_is_refused(moss) -> None:
    moss["spec"]["weights"][0]["upstream"] = {"type": "s3", "url": "s3://bucket-a/key"}
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.REVISION_UNPINNED in _codes(exc)


@pytest.mark.parametrize(
    "sha", [None, "", "ABC", "a" * 63], ids=["missing", "empty", "short", "63"]
)
def test_file_without_a_sha256_is_refused(moss, sha) -> None:
    if sha is None:
        del moss["spec"]["weights"][3]["sha256"]
    else:
        moss["spec"]["weights"][3]["sha256"] = sha
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.SHA256_MISSING in _codes(exc)


def test_export_source_without_a_sha256_is_refused(moss) -> None:
    moss["spec"]["weights"].append(
        {
            "path": "onnx/encoder.onnx",
            "upstream": {
                "type": "export",
                "recipe": "whisper-onnx@1",
                "sources": [
                    {
                        "path": "model.safetensors",
                        "upstream": {"type": "https", "url": "https://x/y"},
                    }
                ],
            },
            "member": "encoder.onnx",
            "sha256": SHA,
        }
    )
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert ErrorCode.SHA256_MISSING in _codes(exc)


@pytest.mark.parametrize("license_id", ["GPL-3.0", "see LICENSE", "openrail"])
def test_disallowed_license_is_refused(moss, license_id) -> None:
    moss["metadata"]["license"] = license_id
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert _codes(exc) == {ErrorCode.LICENSE_DISALLOWED}


@pytest.mark.parametrize("key", sorted(FORBIDDEN_KEYS))
@pytest.mark.parametrize("where", ["spec", "driver", "config"])
def test_driver_code_capabilities_and_schema_keys_are_refused(moss, key, where) -> None:
    target = {
        "spec": moss["spec"],
        "driver": moss["spec"]["runtime"]["drivers"][0],
        "config": moss["spec"]["runtime"]["drivers"][0]["config"],
    }[where]
    target[key] = {"anything": True}
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert exc.value.code is ErrorCode.MANIFEST_FORBIDDEN_KEY


def test_unknown_key_is_refused(moss) -> None:
    moss["spec"]["speech"]["emotion"] = True
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert exc.value.code is ErrorCode.MANIFEST_INVALID
    assert "emotion" in exc.value.message


def test_serving_code_reviewed_at_another_hash_is_refused(moss) -> None:
    moss["spec"]["serving_code"][0]["sha256"] = SHA
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert exc.value.code is ErrorCode.MANIFEST_INVALID


@pytest.mark.parametrize("path", ["/abs.json", "../up.json", "a//b", "a\\b", "./x"])
def test_weight_path_must_be_normalized_relative(moss, path) -> None:
    moss["spec"]["weights"][0]["path"] = path
    with pytest.raises(ManifestError):
        parse_model_package(moss)


def test_platform_binding_is_reserved_for_the_intent_router(moss) -> None:
    moss["spec"]["platform_binding"] = "search-intent-router"
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert exc.value.code is ErrorCode.PLATFORM_BINDING_REFUSED


def test_an_unknown_platform_binding_is_refused(moss) -> None:
    moss["spec"]["platform_binding"] = "search-ranker"
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert any(i.loc == "spec.platform_binding" for i in exc.value.issues)


def test_every_issue_is_reported_at_once(moss) -> None:
    moss["metadata"]["license"] = "GPL-3.0"
    moss["metadata"]["source"]["revision"] = "main"
    del moss["spec"]["weights"][0]["sha256"]
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert {
        ErrorCode.LICENSE_DISALLOWED,
        ErrorCode.REVISION_UNPINNED,
        ErrorCode.SHA256_MISSING,
    } <= _codes(exc)


# ---------------------------------------------------------------------------
# refusals — registry pass
# ---------------------------------------------------------------------------


def _driver(moss: dict[str, Any]) -> dict[str, Any]:
    return moss["spec"]["runtime"]["drivers"][0]


def test_unknown_driver_is_refused(moss, real_registry) -> None:
    _driver(moss)["driver"] = "sagemaker-realtime"
    assert _refused(moss, real_registry).code is ErrorCode.DRIVER_UNKNOWN


def test_future_driver_is_refused(moss, real_registry) -> None:
    _driver(moss).update(driver="sagemaker-serverless", driver_version="0.0.0")
    assert _refused(moss, real_registry).code is ErrorCode.DRIVER_NOT_ACCEPTED


@pytest.mark.parametrize("rng", [">=2.0.0 <3.0.0", "1.0.1", "<1.0.0"])
def test_driver_version_outside_the_registry_is_refused(moss, real_registry, rng) -> None:
    _driver(moss)["driver_version"] = rng
    assert _refused(moss, real_registry).code is ErrorCode.DRIVER_VERSION_UNSATISFIED


def test_malformed_range_is_a_shape_error(moss) -> None:
    _driver(moss)["driver_version"] = "^1.0"
    with pytest.raises(ManifestError) as exc:
        parse_model_package(moss)
    assert exc.value.code is ErrorCode.MANIFEST_INVALID


@pytest.mark.parametrize(
    "mutate",
    [
        lambda c: c.pop("max_capacity"),
        lambda c: c.update(invocation_timeout_seconds=7200),
        lambda c: c.update(instance_types=["g5.xlarge"]),
        lambda c: c.update(memory_mb=1024),
    ],
    ids=["missing-required", "above-ceiling", "bad-instance-type", "other-drivers-knob"],
)
def test_config_failing_the_driver_schema_is_refused(moss, real_registry, mutate) -> None:
    mutate(_driver(moss)["config"])
    err = _refused(moss, real_registry)
    assert err.codes == {ErrorCode.DRIVER_CONFIG_INVALID}
    assert all(i.loc.startswith("spec.runtime.drivers.0.config") for i in err.issues)


def test_undeclared_image_contract_is_refused(moss, real_registry) -> None:
    _driver(moss)["image_contract"] = "lambda-runtime-v1"
    moss["spec"]["images"][0]["contract"] = "lambda-runtime-v1"
    assert ErrorCode.IMAGE_CONTRACT_MISMATCH in _refused(moss, real_registry).codes


def test_undeclared_architecture_is_refused(moss, real_registry) -> None:
    _driver(moss)["architectures"] = ["amd64", "arm64"]
    moss["spec"]["images"].append(
        {"contract": "sagemaker-serving-v1", "architecture": "arm64", "uri": f"r/x@sha256:{SHA}"}
    )
    err = _refused(moss, real_registry)
    assert err.codes == {ErrorCode.IMAGE_CONTRACT_MISMATCH}
    assert err.issues[0].loc == "spec.runtime.drivers.0.architectures"


def test_driver_entry_without_a_matching_image_source_is_refused(moss, real_registry) -> None:
    moss["spec"]["images"][0]["contract"] = "other-contract-v1"
    err = _refused(moss, real_registry)
    assert err.codes == {ErrorCode.IMAGE_CONTRACT_MISMATCH}
    assert any("no spec.images source" in i.message for i in err.issues)


def test_config_architecture_must_be_one_the_entry_names(moss, real_registry) -> None:
    moss["spec"]["runtime"]["drivers"].append(
        {
            "driver": "lambda-container",
            "driver_version": "1.0.0",
            "image_contract": "lambda-runtime-v1",
            "architectures": ["arm64"],
            "config": {"memory_mb": 4096, "timeout_seconds": 600, "architecture": "amd64"},
        }
    )
    moss["spec"]["images"].append(
        {"contract": "lambda-runtime-v1", "architecture": "arm64", "uri": f"r/x@sha256:{SHA}"}
    )
    assert _refused(moss, real_registry).codes == {ErrorCode.IMAGE_CONTRACT_MISMATCH}
