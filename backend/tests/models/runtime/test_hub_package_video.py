"""Generated Hub packages for the ``diffusers-video-async`` profile (Wan 2.2, LTX-2)."""

from __future__ import annotations

import copy
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

from models.runtime.driver_registry import load_registry
from models.runtime.errors import ErrorCode, StateError
from models.runtime.hf_catalog import IMPORT_PROFILES, PROFILE_TASKS
from models.runtime.hub_catalog import import_entry
from models.runtime.hub_package import (
    DIFFUSERS_ASYNC,
    DIFFUSERS_VIDEO_ASYNC,
    INSTANCES,
    PROFILES,
    generate_hub_package,
    unsplittable_gpu_floor,
)
from models.runtime.manifest import ManifestError, load_model_package

WAN_5B = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"
WAN_T2V = "Wan-AI/Wan2.2-T2V-A14B-Diffusers"
WAN_I2V = "Wan-AI/Wan2.2-I2V-A14B-Diffusers"
LTX2 = "Lightricks/LTX-2"
H3 = "MiniMaxAI/MiniMax-H3"
GB = 10**9


def _hv() -> Any:
    path = Path(__file__).resolve().parents[4] / "scripts/model_runtime/hub_vetting.py"
    spec = importlib.util.spec_from_file_location("hub_vetting_video_pin", path)
    hv = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = hv
    spec.loader.exec_module(hv)
    return hv


def _vetting(repo: str, fit: str | None = None) -> dict[str, Any]:
    e = import_entry(repo)
    assert e is not None
    files = [f.model_dump(mode="json", exclude_none=True) for f in e.files]
    v: dict[str, Any] = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": sum(f["size"] for f in files if f["file"].endswith(".safetensors")),
        "files": files,
    }
    if fit:
        v["fit"] = {"instanceType": fit}
    return v


def _generate(repo: str, **over: Any) -> dict[str, Any]:
    v = over.pop("vetting", None) or _vetting(repo)
    args = {
        "repo": repo,
        "revision": v["revision"],
        "variant": "default",
        "profile": "diffusers-video-async",
        "vetting": v,
    }
    args.update(over)
    return generate_hub_package(**args)


# ─── The profile equals the vetting profile ───────────────────────────────


def test_the_profile_is_registered_and_serves_video_tasks() -> None:
    assert PROFILES["diffusers-video-async"] is DIFFUSERS_VIDEO_ASYNC
    assert "diffusers-video-async" in IMPORT_PROFILES
    assert PROFILE_TASKS["diffusers-video-async"] == ("text-to-video", "image-to-video")
    assert DIFFUSERS_VIDEO_ASYNC.capability == "video"
    assert DIFFUSERS_VIDEO_ASYNC.image_ref == DIFFUSERS_ASYNC.image_ref


def test_instances_and_headroom_equal_the_vetting_profile() -> None:
    vet = _hv().DIFFUSERS_VIDEO_ASYNC
    assert tuple(n for n, _ in vet.instances) == DIFFUSERS_VIDEO_ASYNC.instance_types
    assert all(INSTANCES[n].vram_bytes == vram for n, vram in vet.instances)
    assert (vet.headroom_ratio, vet.headroom_min_bytes) == (
        DIFFUSERS_VIDEO_ASYNC.headroom_ratio,
        DIFFUSERS_VIDEO_ASYNC.headroom_min_bytes,
    )
    assert tuple(n for n, *_ in vet.multi_gpu_instances) == (
        DIFFUSERS_VIDEO_ASYNC.multi_gpu_instance_types
    )
    for name, per_gpu, count, host in vet.multi_gpu_instances:
        facts = INSTANCES[name]
        assert (facts.vram_bytes, facts.gpu_count, facts.host_memory_bytes) == (
            per_gpu,
            count,
            host,
        )


def test_the_serving_image_headroom_equals_the_video_profile() -> None:
    src = (
        Path(__file__).resolve().parents[4]
        / "extensions/images/hf-diffusers-serving/1.0.0/src/serve.py"
    ).read_text()
    assert f"VIDEO_HEADROOM_RATIO = {DIFFUSERS_VIDEO_ASYNC.headroom_ratio}" in src
    assert "VIDEO_HEADROOM_MIN_BYTES = 8 * 10**9" in src
    assert DIFFUSERS_VIDEO_ASYNC.headroom_min_bytes == 8 * GB


def test_a_video_clip_gets_the_asynchronous_maximum_timeout() -> None:
    assert DIFFUSERS_VIDEO_ASYNC.invocation_timeout_seconds == 3600


# ─── Instance choices ─────────────────────────────────────────────────────


def test_the_5b_model_fits_one_l40s_and_pools_both_g6e_types() -> None:
    w = 34_179_863_648
    assert DIFFUSERS_VIDEO_ASYNC.fit_instance(w) == "ml.g6e.xlarge"
    choices = DIFFUSERS_VIDEO_ASYNC.instance_choices(w)
    assert choices[0] == "ml.g6e.xlarge" and "ml.g6e.2xlarge" in choices
    assert "ml.p5.4xlarge" in choices and "ml.p4de.24xlarge" in choices


def test_a_14b_model_needs_a_multi_gpu_instance() -> None:
    w = 126_177_598_620
    assert DIFFUSERS_VIDEO_ASYNC.fit_instance(w) is None
    choices = DIFFUSERS_VIDEO_ASYNC.instance_choices(w)
    assert choices[0] == "ml.g6e.12xlarge"
    assert {"ml.p4d.24xlarge", "ml.g6e.24xlarge", "ml.g6e.48xlarge"} <= set(choices)
    # 4 x 24 GB (96 GB) does not hold 126 GB of weights, and 192 GB of host memory is below
    # 1.9 times them: g5.12xlarge is not offered.
    assert "ml.g5.12xlarge" not in choices


def test_ltx2_fits_four_l40s_but_not_one() -> None:
    w = 92_034_380_210
    assert DIFFUSERS_VIDEO_ASYNC.fit_instance(w) is None
    assert DIFFUSERS_VIDEO_ASYNC.instance_choices(w)[0] == "ml.g6e.12xlarge"


# ─── The catalog entries ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("repo", "task", "licence", "scan_review"),
    [
        (WAN_5B, "text-to-video", "Apache-2.0", True),
        (WAN_T2V, "text-to-video", "Apache-2.0", True),
        (WAN_I2V, "image-to-video", "Apache-2.0", False),
        (LTX2, "text-to-video", "LicenseRef-LTX-2-Community", False),
        (H3, "text-to-video", "LicenseRef-MiniMax-H3-Community", False),
    ],
)
def test_each_video_repository_has_a_reviewed_entry(repo, task, licence, scan_review) -> None:
    e = import_entry(repo)
    assert e is not None
    assert (e.profile, e.task, e.license, e.trust) == (
        "diffusers-video-async",
        task,
        licence,
        "reviewed",
    )
    assert (e.scan_review is not None) == scan_review
    assert (e.license_override is not None) == (repo in (LTX2, H3))
    # only diffusers subfolders: no root single-file checkpoint, no duplicate text encoder
    names = [f.file for f in e.files]
    assert all("/" in n or n == "model_index.json" for n in names)
    assert not any(n.startswith("text_encoder/diffusion_pytorch_model") for n in names)
    assert not any(n.endswith((".bin", ".pt", ".ckpt", ".pkl", ".py")) for n in names)


def test_every_video_package_validates_against_the_real_registry() -> None:
    for repo in (WAN_5B, WAN_T2V, WAN_I2V, LTX2, H3):
        package = load_model_package(_generate(repo), load_registry())
        meta = package.package.metadata
        assert meta.capability == "video" and meta.source.repo == repo
        (ref,) = package.package.spec.runtime.drivers
        assert ref.config["invocation_timeout_seconds"] == 3600
        (image,) = package.package.spec.images
        assert image.ref == DIFFUSERS_VIDEO_ASYNC.image_ref


def test_the_5b_package_runs_on_one_gpu_and_the_14b_on_the_multi_gpu_type() -> None:
    (small,) = _generate(WAN_5B)["spec"]["runtime"]["drivers"]
    assert small["config"]["instance_types"] == ["ml.g6e.xlarge"]
    big = _generate(WAN_T2V, vetting=_vetting(WAN_T2V, "ml.g6e.12xlarge"))
    assert big["spec"]["runtime"]["drivers"][0]["config"]["instance_types"] == ["ml.g6e.12xlarge"]


def test_a_pool_of_multi_gpu_types_is_accepted_for_a_14b_model() -> None:
    manifest = _generate(
        WAN_I2V,
        vetting=_vetting(WAN_I2V, "ml.g6e.12xlarge"),
        instance_types=["ml.g6e.12xlarge", "ml.p4d.24xlarge"],
    )
    cfg = manifest["spec"]["runtime"]["drivers"][0]["config"]
    assert cfg["instance_types"] == ["ml.g6e.12xlarge", "ml.p4d.24xlarge"]


def test_a_single_gpu_instance_is_refused_for_a_14b_model() -> None:
    with pytest.raises(StateError) as exc:
        _generate(
            WAN_T2V,
            vetting=_vetting(WAN_T2V, "ml.g6e.12xlarge"),
            instance_type="ml.g6e.xlarge",
        )
    assert exc.value.code == ErrorCode.INSTANCE_NOT_ALLOWED


def test_the_ltx2_licence_is_scoped_to_its_repository() -> None:
    manifest = _generate(LTX2)
    assert manifest["metadata"]["license"] == "LicenseRef-LTX-2-Community"
    load_model_package(manifest, load_registry())
    other = copy.deepcopy(manifest)
    other["metadata"]["source"]["repo"] = "someone/ltx-2-copy"
    with pytest.raises(ManifestError):
        load_model_package(other, load_registry())


# ─── MiniMax-H3 ───────────────────────────────────────────────────────────


def test_the_h3_entry_stages_one_partition_and_no_original_checkpoint() -> None:
    e = import_entry(H3)
    assert e is not None
    names = [f.file for f in e.files]
    assert not any(n.startswith(("transformer_ref/", "FL2VA/", "Ref2VA/")) for n in names)
    assert "audio_scheduler/scheduler_config.json" in names
    assert "explicit permission from minimax" in e.license_override.decision.lower()
    assert sum(f.size for f in e.files if f.file.endswith(".safetensors")) < 145 * GB


def test_the_h3_floor_equals_vetting_and_allows_only_80_gb_gpus() -> None:
    e = import_entry(H3)
    files = [(f.file, f.size) for f in e.files]
    floor = unsplittable_gpu_floor(files, DIFFUSERS_VIDEO_ASYNC.headroom_min_bytes)
    assert floor == _hv().unsplittable_gpu_floor(files, DIFFUSERS_VIDEO_ASYNC.headroom_min_bytes)
    assert floor > 48 * GB
    weights = sum(s for n, s in files if n.endswith(".safetensors"))
    # Without the floor the 192 GB g6e.12xlarge would be offered; no component fits its 48 GB GPUs.
    assert DIFFUSERS_VIDEO_ASYNC.instance_choices(weights)[0] == "ml.g6e.12xlarge"
    assert DIFFUSERS_VIDEO_ASYNC.instance_choices(weights, floor) == [
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
    ]
    assert (
        unsplittable_gpu_floor(
            [(n, s) for n, s in files if n != "audio_scheduler/scheduler_config.json"], 8 * GB
        )
        == 0
    )


def test_the_h3_package_runs_on_p4de_and_refuses_an_l40s_type() -> None:
    manifest = _generate(H3, vetting=_vetting(H3, "ml.p4de.24xlarge"))
    cfg = manifest["spec"]["runtime"]["drivers"][0]["config"]
    assert cfg["instance_types"] == ["ml.p4de.24xlarge"]
    with pytest.raises(StateError) as exc:
        _generate(H3, vetting=_vetting(H3, "ml.p4de.24xlarge"), instance_type="ml.g6e.12xlarge")
    assert exc.value.code == ErrorCode.INSTANCE_NOT_ALLOWED
