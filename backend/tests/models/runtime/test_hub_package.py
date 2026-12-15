"""Generated Hub packages."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from models.runtime.driver_registry import load_registry
from models.runtime.errors import ErrorCode, StateError
from models.runtime.hub_catalog import import_entry
from models.runtime.hub_package import (
    DIFFUSERS_ASYNC,
    HUB_MODEL_PREFIX,
    TEI_ASYNC,
    generate_hub_package,
    hub_model_id,
    manifest_digest,
)
from models.runtime.manifest import ManifestError, load_model_package

REPO = "black-forest-labs/FLUX.1-schnell"


def _vetting() -> dict[str, Any]:
    e = import_entry(REPO)
    assert e is not None
    return {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": 33_720_953_870,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
    }


def _generate(**over: Any) -> dict[str, Any]:
    v = _vetting()
    args = {
        "repo": REPO,
        "revision": v["revision"],
        "variant": "default",
        "profile": "diffusers-async",
        "vetting": v,
    }
    args.update(over)
    return generate_hub_package(**args)


def test_the_flux_package_validates_against_the_real_registry() -> None:
    manifest = _generate()
    package = load_model_package(manifest, load_registry())
    meta = package.package.metadata
    assert meta.model_id.startswith(HUB_MODEL_PREFIX) and meta.version == _vetting()["revision"]
    assert meta.source.repo == REPO and meta.license == "Apache-2.0" and meta.capability == "image"
    spec = package.package.spec
    assert len(spec.weights) == 23 and all(w.size for w in spec.weights)
    (ref,) = spec.runtime.drivers
    assert ref.driver == "sagemaker-async" and ref.config["instance_types"] == ["ml.g6e.xlarge"]
    # 34 GB of weights: 900 s + 30 s per GB
    assert ref.config["provision_timeout_seconds"] == 900 + 30 * 34
    (image,) = spec.images
    assert image.ref == DIFFUSERS_ASYNC.image_ref
    # nothing from the repository chooses code: no serving code, no platform binding
    assert spec.serving_code == [] and spec.platform_binding is None


def test_every_weight_is_pinned_to_the_commit_with_its_catalog_hash() -> None:
    manifest = _generate()
    entry = import_entry(REPO)
    want = {f.file: f.sha256 for f in entry.files}
    for w in manifest["spec"]["weights"]:
        assert w["sha256"] == want[w["path"]]
        assert f"/resolve/{entry.revision}/" in w["upstream"]["url"]


def test_generation_is_deterministic() -> None:
    a, b = _generate(), _generate()
    assert manifest_digest(a) == manifest_digest(b)
    shuffled = _vetting()
    shuffled["files"] = list(reversed(shuffled["files"]))
    assert manifest_digest(_generate(vetting=shuffled)) == manifest_digest(a)


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda v: v.update(passed=False), ErrorCode.PREFLIGHT_NOT_PASSED),
        (lambda v: v.update(repo="other/repo"), ErrorCode.PREFLIGHT_MISMATCH),
        (lambda v: v.update(revision="0" * 40), ErrorCode.PREFLIGHT_MISMATCH),
        (lambda v: v.update(files=[]), ErrorCode.PREFLIGHT_MISMATCH),
        (lambda v: v["files"][0].pop("sha256"), ErrorCode.HASH_MISMATCH),
    ],
)
def test_an_unusable_vetting_result_is_refused(mutate, code) -> None:
    v = copy.deepcopy(_vetting())
    mutate(v)
    with pytest.raises(StateError) as exc:
        _generate(vetting=v)
    assert exc.value.code == code


def test_files_that_do_not_fit_the_instance_storage_are_refused() -> None:
    v = _vetting()
    v["files"][0] = {**v["files"][0], "size": 300 * 10**9}
    with pytest.raises(StateError, match="storage"):
        _generate(vetting=v)


def test_a_disallowed_license_never_validates() -> None:
    v = _vetting()
    v["license"] = "CC-BY-NC-4.0"
    with pytest.raises(ManifestError):
        load_model_package(_generate(vetting=v), load_registry())


def test_model_ids_are_slugs_and_distinguish_lookalike_repos() -> None:
    ids = {hub_model_id(r, "default") for r in ("Org/Model_X", "org/model-x", "org-model/x")}
    assert len(ids) == 3
    assert hub_model_id(REPO, "default") != hub_model_id(REPO, "fp8")
    for i in ids:
        assert i == i.lower() and "/" not in i and "_" not in i


def test_a_shipped_package_still_needs_semver() -> None:
    manifest = _generate()
    manifest["metadata"]["version"] = "main"
    with pytest.raises(ManifestError):
        load_model_package(manifest, load_registry())
    manifest["metadata"]["source"] = {"type": "first-party"}
    manifest["metadata"]["version"] = "0" * 40
    with pytest.raises(ManifestError):
        load_model_package(manifest, load_registry())


def test_the_instance_choice_matches_vetting() -> None:
    """The package and the catalog pick the instance exactly as vetting does."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[4] / "scripts/model_runtime/hub_vetting.py"
    spec = importlib.util.spec_from_file_location("hub_vetting_pin", path)
    hv = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = hv  # dataclasses resolve their module by name
    spec.loader.exec_module(hv)
    from models.runtime.hub_package import DIFFUSERS_ASYNC, INSTANCES

    vet = hv.DIFFUSERS_ASYNC
    assert tuple(n for n, _ in vet.instances) == DIFFUSERS_ASYNC.instance_types
    assert all(INSTANCES[n].vram_bytes == vram for n, vram in vet.instances)
    assert (vet.headroom_ratio, vet.headroom_min_bytes) == (
        DIFFUSERS_ASYNC.headroom_ratio,
        DIFFUSERS_ASYNC.headroom_min_bytes,
    )
    for gb in (4, 9, 15, 17, 30, 34, 40, 45):
        w = gb * 10**9
        need = w + vet.headroom(w)
        want = next((n for n, vram in vet.instances if need <= vram), None)
        assert DIFFUSERS_ASYNC.fit_instance(w) == want, gb


def _with_fit(instance: str) -> dict[str, Any]:
    v = _vetting()
    v["fit"] = {"instanceType": instance}
    return v


def test_flux_may_run_on_the_fitted_or_a_larger_instance_only() -> None:
    # FLUX: the fitted L40S, then the A10G serving it by offload, then the H100.
    assert DIFFUSERS_ASYNC.instance_choices(33_720_953_870) == [
        "ml.g6e.xlarge",
        "ml.g5.8xlarge",
        "ml.p5.4xlarge",
        "ml.p5.48xlarge",
        "ml.p4de.24xlarge",
    ]
    # A model that fits a 24 GB GPU never offloads, so the A10G is not offered for it.
    assert DIFFUSERS_ASYNC.instance_choices(10 * 10**9) == [
        "ml.g6.2xlarge",
        "ml.g6e.xlarge",
        "ml.p5.4xlarge",
        "ml.p5.48xlarge",
        "ml.p4de.24xlarge",
    ]
    # 68 GB (Qwen-Image's size): past every single GPU, split across the GPUs of p4d.24xlarge
    # (8 x 40 GB) or g5.12xlarge (4 x 24 GB).
    assert DIFFUSERS_ASYNC.instance_choices(68 * 10**9) == [
        "ml.p4d.24xlarge",
        "ml.g5.12xlarge",
        "ml.g6e.12xlarge",
        "ml.g6.12xlarge",
        "ml.g5.48xlarge",
        "ml.g6.48xlarge",
        "ml.g6e.24xlarge",
        "ml.g6e.48xlarge",
        "ml.g5.24xlarge",
        "ml.g6.24xlarge",
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
        "ml.g6e.8xlarge",
        "ml.g6e.16xlarge",
    ]
    # 120 GB: too big for the 24 GB x 4 instances; g6e.12xlarge and the 8-GPU ones serve it.
    assert DIFFUSERS_ASYNC.instance_choices(120 * 10**9) == [
        "ml.p4d.24xlarge",
        "ml.g6e.12xlarge",
        "ml.g5.48xlarge",
        "ml.g6.48xlarge",
        "ml.g6e.24xlarge",
        "ml.g6e.48xlarge",
        "ml.g5.24xlarge",
        "ml.g6.24xlarge",
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
        "ml.g6e.8xlarge",
        "ml.g6e.16xlarge",
    ]
    # FLUX.2 [dev] (113 GB of weights, 135 GB with headroom): the 8 x 80 GB instances split it
    # across their GPUs, as do p4d and the 4 x 48 GB g6e ones.
    flux2 = DIFFUSERS_ASYNC.instance_choices(112_900_000_000)
    for instance in (
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
        "ml.g6e.24xlarge",
        "ml.g6e.48xlarge",
        "ml.g6e.12xlarge",
    ):
        assert instance in flux2
    assert flux2.count("ml.p4de.24xlarge") == 1
    # 900 GB: past every GPU memory; only p5.48xlarge's 2 TB of host memory serves it (offload).
    assert DIFFUSERS_ASYNC.instance_choices(900 * 10**9) == ["ml.p5.48xlarge"]
    # 2 TB of weights fits no instance.
    assert DIFFUSERS_ASYNC.instance_choices(2_000 * 10**9) == []


def test_the_multi_gpu_instances_equal_vetting() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    from models.runtime.hub_package import INSTANCES, OFFLOAD_HOST_RATIO

    path = Path(__file__).resolve().parents[4] / "scripts/model_runtime/hub_vetting.py"
    spec = importlib.util.spec_from_file_location("hub_vetting_multi", path)
    hv = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = hv
    spec.loader.exec_module(hv)
    vet = hv.DIFFUSERS_ASYNC.multi_gpu_instances
    assert tuple(n for n, *_ in vet) == DIFFUSERS_ASYNC.multi_gpu_instance_types
    for name, per_gpu, count, host in vet:
        facts = INSTANCES[name]
        assert (facts.vram_bytes, facts.gpu_count, facts.host_memory_bytes) == (
            per_gpu,
            count,
            host,
        )
    assert hv.OFFLOAD_HOST_RATIO == OFFLOAD_HOST_RATIO


def test_the_offload_rule_equals_the_image() -> None:
    import importlib.util
    from pathlib import Path

    from models.runtime.hub_package import OFFLOAD_HOST_RATIO

    root = Path(__file__).resolve().parents[4]
    path = root / "extensions/images/hf-diffusers-serving/1.0.0/src/serve.py"
    src = path.read_text()
    assert f"OFFLOAD_HOST_RATIO = {OFFLOAD_HOST_RATIO}" in src
    assert DIFFUSERS_ASYNC.image_ref == "extensions/images/hf-diffusers-serving/1.0.0"
    del importlib


def test_a_chosen_larger_instance_replaces_the_fitted_one() -> None:
    manifest = _generate(vetting=_with_fit("ml.g6e.xlarge"), instance_type="ml.p5.48xlarge")
    (driver,) = manifest["spec"]["runtime"]["drivers"]
    assert driver["config"]["instance_types"] == ["ml.p5.48xlarge"]
    assert load_model_package(manifest, load_registry())


@pytest.mark.parametrize("instance", ["ml.g6.2xlarge", "ml.c5.xlarge"])
def test_an_instance_the_weights_do_not_fit_or_outside_the_profile_is_refused(instance) -> None:
    with pytest.raises(StateError) as exc:
        _generate(vetting=_with_fit("ml.g6e.xlarge"), instance_type=instance)
    assert exc.value.code == ErrorCode.INSTANCE_NOT_ALLOWED


# ── tei-async ───────────────────────────────────────────────────

BGE = "BAAI/bge-small-en-v1.5"


def _bge_vetting(**over: Any) -> dict[str, Any]:
    e = import_entry(BGE)
    assert e is not None and e.profile == "tei-async"
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": 133_466_304,
        "fit": {"instanceType": "ml.m5.xlarge"},
        "embeddingDim": 384,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
    }
    v.update(over)
    return v


def _bge(**over: Any) -> dict[str, Any]:
    v = _bge_vetting(**over)
    return generate_hub_package(
        repo=BGE, revision=v["revision"], variant="default", profile="tei-async", vetting=v
    )


def test_a_tei_package_is_an_embed_model_on_a_cpu_instance_with_a_volume() -> None:
    manifest = _bge()
    package = load_model_package(manifest, load_registry())
    assert package.package.metadata.capability == "embed"
    spec = package.package.spec
    assert spec.embedding is not None and spec.embedding.output_dim == 384
    assert spec.embedding.input_name == "inputs"
    (ref,) = spec.runtime.drivers
    assert ref.driver == "sagemaker-async"
    assert ref.config["instance_types"] == ["ml.m5.xlarge"]
    assert ref.config["volume_size_gb"] == 30  # no local NVMe on m5: an EBS volume
    (image,) = spec.images
    assert image.ref == "extensions/images/tei-cpu-serving/1.0.0"


def test_a_tei_vetting_without_a_width_is_refused() -> None:
    with pytest.raises(StateError) as exc:
        _bge(embeddingDim=None)
    assert exc.value.code == ErrorCode.PREFLIGHT_MISMATCH


def test_the_tei_profiles_agree_with_vetting() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    from models.runtime.hub_package import INSTANCES, TEI_ASYNC

    path = Path(__file__).resolve().parents[4] / "scripts/model_runtime/hub_vetting.py"
    spec = importlib.util.spec_from_file_location("hub_vetting_tei", path)
    assert spec is not None and spec.loader is not None
    hv = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = hv
    spec.loader.exec_module(hv)
    vet = hv.TEI_ASYNC
    assert tuple(n for n, _ in vet.instances) == TEI_ASYNC.instance_types
    assert all(INSTANCES[n].vram_bytes == mem for n, mem in vet.instances)
    assert (vet.headroom_ratio, vet.headroom_min_bytes) == (
        TEI_ASYNC.headroom_ratio,
        TEI_ASYNC.headroom_min_bytes,
    )


# ── onnx-asr-lambda ─────────────────────────────────────────────

WHISPER = "onnx-community/whisper-base"


def test_a_whisper_onnx_package_runs_on_lambda_with_the_image_names() -> None:
    e = import_entry(WHISPER)
    assert e is not None and e.profile == "onnx-asr-lambda"
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": 76_894_612,
        "fit": {},
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
    }
    manifest = generate_hub_package(
        repo=WHISPER, revision=e.revision, variant="default", profile="onnx-asr-lambda", vetting=v
    )
    package = load_model_package(manifest, load_registry())
    assert package.package.metadata.capability == "transcribe"
    spec = package.package.spec
    paths = {w.path for w in spec.weights}
    # The image loads these names at the bundle root (onnx-asr asr_assets.REQUIRED_MEMBERS).
    assert paths == {
        "encoder_model_int8.onnx",
        "decoder_model_merged_int8.onnx",
        "preprocessor_config.json",
        "config.json",
        "generation_config.json",
        "tokenizer.json",
    }
    encoder = next(w for w in spec.weights if w.path == "encoder_model_int8.onnx")
    assert encoder.upstream.url.endswith("/onnx/encoder_model_int8.onnx")
    (ref,) = spec.runtime.drivers
    assert ref.driver == "lambda-container" and ref.config["memory_mb"] == 4096
    assert spec.limits is not None and spec.limits.max_input_duration_seconds == 1200
    assert spec.images[0].ref == "extensions/images/onnx-asr/1.0.0"


def test_the_onnx_asr_profile_names_what_the_image_requires() -> None:
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[4]
    tree = ast.parse((root / "extensions/images/onnx-asr/1.0.0/src/asr_assets.py").read_text())
    required = next(
        ast.literal_eval(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "REQUIRED_MEMBERS"
    )
    import importlib.util
    import sys

    from models.runtime.hub_package import ONNX_ASR_LAMBDA, _logical

    path = root / "scripts/model_runtime/hub_vetting.py"
    spec = importlib.util.spec_from_file_location("hub_vetting_asr", path)
    hv = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = hv
    spec.loader.exec_module(hv)
    assert {_logical(ONNX_ASR_LAMBDA, p) for p in hv.ONNX_ASR_LAMBDA.required} == set(required)


# ── onnx-vision-lambda ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("repo", "task", "labels", "outputs"),
    [
        (
            "onnx-community/swin-tiny-patch4-window7-224-ONNX",
            "image-classification",
            1000,
            ["logits"],
        ),
        ("onnx-community/rtdetr_v2_r18vd-ONNX", "object-detection", 80, ["logits", "pred_boxes"]),
    ],
)
def test_a_vision_package_is_a_lambda_model_with_its_graph_contract(
    repo, task, labels, outputs
) -> None:
    e = import_entry(repo)
    assert e is not None and e.profile == "onnx-vision-lambda"
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "fit": {},
        "vision": {"task": task, "numLabels": labels},
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
    }
    manifest = generate_hub_package(
        repo=repo, revision=e.revision, variant="default", profile=e.profile, vetting=v
    )
    package = load_model_package(manifest, load_registry())
    assert package.package.metadata.capability == "vision"
    spec = package.package.spec
    assert {w.path for w in spec.weights} == {
        "model.onnx",
        "config.json",
        "preprocessor_config.json",
    }
    assert spec.vision is not None and spec.vision.task == task
    assert spec.vision.output_names == outputs and spec.vision.num_labels == labels
    (ref,) = spec.runtime.drivers
    assert ref.driver == "lambda-container" and ref.config["memory_mb"] == 3072


def test_a_vision_vetting_without_its_task_is_refused() -> None:
    e = import_entry("onnx-community/rtdetr_v2_r18vd-ONNX")
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
    }
    with pytest.raises(StateError):
        generate_hub_package(
            repo=e.repo, revision=e.revision, variant="default", profile=e.profile, vetting=v
        )


# ── vllm-async ──────────────────────────────────────────────────

QWEN = "Qwen/Qwen2.5-7B-Instruct"


def _qwen_vetting(**over: Any) -> dict[str, Any]:
    e = import_entry(QWEN)
    assert e is not None and e.profile == "vllm-async" and e.task == "text-generation"
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": sum(f.size for f in e.files if f.file.endswith(".safetensors")),
        "fit": {"instanceType": "ml.g5.2xlarge"},
        "text": {"contextLength": 32768},
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
    }
    v.update(over)
    return v


def _qwen(**over: Any) -> dict[str, Any]:
    v = _qwen_vetting(**over)
    return generate_hub_package(
        repo=QWEN, revision=v["revision"], variant="default", profile="vllm-async", vetting=v
    )


def test_a_vllm_package_is_a_text_model_on_one_gpu_with_its_chat_contract() -> None:
    package = load_model_package(_qwen(), load_registry())
    assert package.package.metadata.capability == "text"
    spec = package.package.spec
    assert spec.text is not None
    assert (spec.text.context_length, spec.text.max_model_len) == (32768, 16384)
    assert spec.text.max_output_tokens == 4096
    (ref,) = spec.runtime.drivers
    assert ref.driver == "sagemaker-async"
    assert ref.config["instance_types"] == ["ml.g5.2xlarge"]
    assert "volume_size_gb" not in ref.config  # g5 brings 450 GB of NVMe
    assert ref.config["invocation_timeout_seconds"] == 900
    # The vLLM DLC is CUDA 13: the host image must have the 580 driver.
    assert ref.config["inference_ami_version"] == "al2023-ami-sagemaker-inference-gpu-4-1"
    (image,) = spec.images
    assert image.ref == "extensions/images/vllm-serving/1.0.0"
    assert image.architecture == "amd64"
    assert {w.path for w in spec.weights} >= {
        "model-00001-of-00004.safetensors",
        "tokenizer_config.json",
    }


def test_a_short_context_model_keeps_its_own_length() -> None:
    spec = load_model_package(_qwen(text={"contextLength": 8192}), load_registry()).package.spec
    assert spec.text is not None and spec.text.max_model_len == 8192


@pytest.mark.parametrize("text", [None, {}, {"contextLength": 0}, {"contextLength": 4096}])
def test_a_vllm_vetting_without_a_usable_context_is_refused(text) -> None:
    with pytest.raises(StateError) as exc:
        _qwen(text=text)
    assert exc.value.code == ErrorCode.PREFLIGHT_MISMATCH


def test_the_vllm_profiles_agree_with_vetting() -> None:
    import importlib.util
    import sys
    from pathlib import Path

    from models.runtime.hub_package import INSTANCES, VLLM_ASYNC

    path = Path(__file__).resolve().parents[4] / "scripts/model_runtime/hub_vetting.py"
    spec = importlib.util.spec_from_file_location("hub_vetting_vllm", path)
    assert spec is not None and spec.loader is not None
    hv = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = hv
    spec.loader.exec_module(hv)
    vet = hv.VLLM_ASYNC
    assert tuple(n for n, _ in vet.instances) == VLLM_ASYNC.instance_types
    assert all(INSTANCES[n].vram_bytes == mem for n, mem in vet.instances)
    assert (vet.headroom_ratio, vet.headroom_min_bytes) == (
        VLLM_ASYNC.headroom_ratio,
        VLLM_ASYNC.headroom_min_bytes,
    )


SAM2 = "facebook/sam2.1-hiera-large"


def _sam2_vetting(**over: Any) -> dict[str, Any]:
    e = import_entry(SAM2)
    assert e is not None
    return {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": 897_897_416,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
        "segmentation": {"family": "sam2"},
        **over,
    }


def test_the_sam2_package_declares_its_family_and_prompts() -> None:
    e = import_entry(SAM2)
    assert e is not None and e.scan_review is not None and e.profile == "sam-async"
    v = _sam2_vetting()
    manifest = generate_hub_package(
        repo=SAM2, revision=v["revision"], variant="default", profile="sam-async", vetting=v
    )
    package = load_model_package(manifest, load_registry())
    spec = package.package.spec
    assert package.package.metadata.capability == "segment"
    assert spec.segmentation is not None
    assert spec.segmentation.family == "sam2"
    assert spec.segmentation.prompts == ["box", "point", "auto"]
    (ref,) = spec.runtime.drivers
    assert ref.config["instance_types"] == ["ml.g5.xlarge"]
    assert spec.images[0].ref == "extensions/images/sam-serving/1.0.0"


def test_a_segmentation_package_needs_the_family_vetting_read() -> None:
    v = _sam2_vetting(segmentation={})
    with pytest.raises(StateError) as exc:
        generate_hub_package(
            repo=SAM2, revision=v["revision"], variant="default", profile="sam-async", vetting=v
        )
    assert exc.value.code == ErrorCode.PREFLIGHT_MISMATCH


def test_the_sam3_package_carries_its_scoped_licence_and_concept_prompts() -> None:
    e = import_entry("facebook/sam3")
    assert e is not None and e.license == "LicenseRef-SAM"
    assert e.license_override is not None and e.scan_review is not None
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": 3_439_938_512,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
        "segmentation": {"family": "sam3"},
    }
    manifest = generate_hub_package(
        repo=e.repo, revision=e.revision, variant="default", profile="sam-async", vetting=v
    )
    package = load_model_package(manifest, load_registry())
    assert package.package.metadata.license == "LicenseRef-SAM"
    seg = package.package.spec.segmentation
    assert seg is not None and seg.family == "sam3" and seg.prompts == ["text", "box"]
    # The scoped licence is refused for any other repository.
    other = copy.deepcopy(manifest)
    other["metadata"]["source"]["repo"] = "someone/sam3-copy"
    with pytest.raises(ManifestError):
        load_model_package(other, load_registry())


def test_the_unsloth_sam31_copy_shares_the_sam_licence_scope_and_loads_as_sam3() -> None:
    e = import_entry("unsloth/sam3.1")
    assert e is not None and e.license == "LicenseRef-SAM" and e.profile == "sam-async"
    assert e.license_override is not None
    v = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": 1_680_935_372,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
        "segmentation": {"family": "sam3"},
    }
    manifest = generate_hub_package(
        repo=e.repo, revision=e.revision, variant="default", profile="sam-async", vetting=v
    )
    package = load_model_package(manifest, load_registry())
    assert package.package.spec.segmentation.family == "sam3"
    # Only the two approved repositories hold the scoped licence; a pickle is never staged.
    assert not any(f.file.endswith((".pt", ".pth")) for f in e.files)
    other = copy.deepcopy(manifest)
    other["metadata"]["source"]["repo"] = "someone/sam3.1-copy"
    with pytest.raises(ManifestError):
        load_model_package(other, load_registry())


def test_a_list_of_instances_is_a_pool_in_priority_order_with_a_scaled_timeout() -> None:
    single = _generate(vetting=_with_fit("ml.g6e.xlarge"))["spec"]["runtime"]["drivers"][0][
        "config"
    ]
    pool = ["ml.g6e.xlarge", "ml.p5.4xlarge", "ml.p5.48xlarge"]
    manifest = _generate(vetting=_with_fit("ml.g6e.xlarge"), instance_types=pool)
    config = manifest["spec"]["runtime"]["drivers"][0]["config"]
    assert config["instance_types"] == pool
    assert "volume_size_gb" not in config
    assert config["provision_timeout_seconds"] == min(single["provision_timeout_seconds"] * 3, 3600)
    assert config["provision_timeout_seconds"] > single["provision_timeout_seconds"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"instance_types": ["ml.g6e.xlarge", "ml.g6.2xlarge"]},  # does not fit
        {"instance_types": ["ml.g6e.xlarge", "ml.g6e.xlarge"]},  # repeats
        {"instance_type": "ml.p5.4xlarge", "instance_types": ["ml.p5.48xlarge"]},  # both forms
    ],
)
def test_a_pool_naming_an_unfit_repeated_or_double_form_instance_is_refused(kwargs) -> None:
    with pytest.raises(StateError) as exc:
        _generate(vetting=_with_fit("ml.g6e.xlarge"), **kwargs)
    assert exc.value.code == ErrorCode.INSTANCE_NOT_ALLOWED


def test_a_pool_cannot_mix_nvme_and_ebs_instances_and_a_cpu_pool_gets_one_volume() -> None:
    cfg = lambda t: TEI_ASYNC.driver_config(10**9, 10**9, t)  # noqa: E731
    with pytest.raises(StateError) as exc:
        cfg(["ml.m5.xlarge", "ml.g6e.xlarge"])
    assert exc.value.code == ErrorCode.PLACEMENT_INVALID
    assert "ml.m5.xlarge" in exc.value.message
    pool = cfg(["ml.m5.xlarge", "ml.m5.2xlarge"])
    assert pool["instance_types"] == ["ml.m5.xlarge", "ml.m5.2xlarge"]
    assert pool["volume_size_gb"] >= 30
    assert "volume_size_gb" not in cfg(["ml.g6e.xlarge", "ml.g6e.12xlarge"])


def test_the_new_multi_gpu_offload_and_larger_instances_are_choices() -> None:
    assert "ml.g6e.24xlarge" in DIFFUSERS_ASYNC.instance_choices(68 * 10**9)
    assert "ml.g6e.8xlarge" in DIFFUSERS_ASYNC.instance_choices(60 * 10**9)
    assert "ml.p4de.24xlarge" in DIFFUSERS_ASYNC.instance_choices(33_720_953_870)
