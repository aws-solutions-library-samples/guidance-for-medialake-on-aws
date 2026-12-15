"""``diffusers-video-async`` vetting against the recorded Wan 2.2 and LTX-2 snapshots."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("hub_vetting_video", HERE / "hub_vetting.py")
assert _spec is not None and _spec.loader is not None
hv = importlib.util.module_from_spec(_spec)
sys.modules["hub_vetting_video"] = hv
_spec.loader.exec_module(hv)

SNAPSHOTS = HERE.parents[1] / "extensions" / "models" / "hub-snapshots"
PROFILE = "diffusers-video-async"
REVIEW = hv.ScanReview(decision="d", reviewer="r", mr="m")
LTX_LICENCE = hv.LicenseOverride(
    license_name="ltx-2-community-license-agreement",
    spdx="LicenseRef-LTX-2-Community",
    decision="d",
    reviewer="r",
    mr="m",
)
H3_LICENCE = hv.LicenseOverride(
    license_name="minimax-h3-community-license-agreement",
    spdx="LicenseRef-MiniMax-H3-Community",
    decision="d",
    reviewer="r",
    mr="m",
)
REPOS = {
    "h3": "MiniMaxAI/MiniMax-H3",
    "wan5b": "Wan-AI/Wan2.2-TI2V-5B-Diffusers",
    "t2v": "Wan-AI/Wan2.2-T2V-A14B-Diffusers",
    "i2v": "Wan-AI/Wan2.2-I2V-A14B-Diffusers",
    "ltx": "Lightricks/LTX-2",
}


def _snap(repo: str) -> dict:
    path = next((SNAPSHOTS / repo.split("/")[0]).glob(f"{repo.split('/')[1]}@*.json"))
    return json.loads(path.read_text())


def _vet(repo: str, snap: dict | None = None, **kw):
    snap = snap or _snap(repo)
    contents = {k: v["content"].encode() for k, v in snap["files"].items() if "content" in v}
    return hv.vet_hub_model(
        repo=repo,
        revision=snap["request"]["revision"],
        profile=PROFILE,
        api=snap["api"],
        contents=contents,
        has_import_token=True,
        **kw,
    )


@pytest.mark.parametrize(
    ("key", "kw", "instance", "plan"),
    [
        ("wan5b", {"scan_review": REVIEW}, "ml.g6e.xlarge", "gpu"),
        ("t2v", {"scan_review": REVIEW}, "ml.g6e.12xlarge", "multi-gpu"),
        ("i2v", {}, "ml.g6e.12xlarge", "multi-gpu"),
        ("ltx", {"license_override": LTX_LICENCE}, "ml.g6e.12xlarge", "multi-gpu"),
    ],
)
def test_the_recorded_snapshots_pass(key, kw, instance, plan) -> None:
    v = _vet(REPOS[key], **kw)
    assert v.refusals == [], [r.as_dict() for r in v.refusals]
    assert (v.fit["instanceType"], v.fit["plan"]) == (instance, plan)


def test_ltx2_stages_only_the_diffusers_subfolders_once() -> None:
    v = _vet(REPOS["ltx"], license_override=LTX_LICENCE)
    names = [f.path for f in v.selected]
    assert not [n for n in names if "/" not in n and n != "model_index.json"]
    assert not [n for n in names if n.startswith("text_encoder/diffusion_pytorch_model")]
    assert not [
        n for n in names if n.startswith("latent_upsampler/") and n.endswith(".safetensors")
    ]
    assert sum(1 for n in names if n.startswith("text_encoder/model-")) == 11
    assert 90 * 10**9 < v.weight_bytes < 95 * 10**9  # 94 GB, not the repository's 314 GB


def test_wan_stages_no_sentencepiece_model_so_a_scan_review_stays_in_its_suffixes() -> None:
    v = _vet(REPOS["wan5b"], scan_review=REVIEW)
    assert not [f.path for f in v.selected if not f.path.endswith(hv.SCAN_REVIEW_SUFFIXES)]


def test_wan_ai_and_lightricks_may_be_reviewed_but_others_may_not() -> None:
    # Lightricks and black-forest-labs were approved on 2026-12-10 (gated LTX-2.5 and FLUX.2).
    assert {"Wan-AI", "Lightricks", "black-forest-labs"} <= hv.SCAN_REVIEW_OWNERS
    assert "someone" not in hv.SCAN_REVIEW_OWNERS
    assert [r.code for r in _vet(REPOS["wan5b"]).refusals] == ["SECURITY_SCAN"]
    snap = _snap(REPOS["wan5b"])
    # an unscanned repository of another publisher is refused even with a review
    v = hv.vet_hub_model(
        repo="someone/Wan2.2-copy",
        revision=snap["request"]["revision"],
        profile=PROFILE,
        api=snap["api"] | {"id": "someone/Wan2.2-copy"},
        has_import_token=True,
        scan_review=REVIEW,
    )
    assert "SECURITY_SCAN" in [r.code for r in v.refusals]


def test_a_scan_that_flags_a_staged_file_is_refused_even_with_a_review() -> None:
    snap = copy.deepcopy(_snap(REPOS["wan5b"]))
    snap["api"]["securityRepoStatus"] = {
        "scansDone": False,
        "filesWithIssues": [
            {"path": "transformer/diffusion_pytorch_model-00001-of-00005.safetensors"}
        ],
    }
    v = _vet(REPOS["wan5b"], snap, scan_review=REVIEW)
    assert "SECURITY_SCAN" in [r.code for r in v.refusals]


def test_the_ltx2_licence_needs_its_override_and_is_scoped_to_its_repository() -> None:
    assert "R9.4" in [r.rule for r in _vet(REPOS["ltx"]).refusals]
    assert hv.SCOPED_LICENSES["LicenseRef-LTX-2-Community"] == frozenset(
        {"Lightricks/LTX-2", "Lightricks/LTX-2.5", "Lightricks/LTX-2.5-Diffusers"}
    )
    snap = _snap(REPOS["ltx"])
    v = hv.vet_hub_model(
        repo="someone/LTX-2",
        revision=snap["request"]["revision"],
        profile=PROFILE,
        api=snap["api"] | {"id": "someone/LTX-2"},
        has_import_token=True,
        license_override=LTX_LICENCE,
    )
    assert "LICENSE_NOT_ALLOWED" in [r.code for r in v.refusals]


def test_the_image_profile_refuses_a_video_repository() -> None:
    snap = _snap(REPOS["wan5b"])
    contents = {k: v["content"].encode() for k, v in snap["files"].items() if "content" in v}
    v = hv.vet_hub_model(
        repo=REPOS["wan5b"],
        revision=snap["request"]["revision"],
        profile="diffusers-async",
        api=snap["api"],
        contents=contents,
        has_import_token=True,
        scan_review=REVIEW,
    )
    assert "REMOTE_CODE" in [r.code for r in v.refusals]


def test_the_video_profile_refuses_an_image_pipeline_and_foreign_components() -> None:
    prof = hv.PROFILES[PROFILE]
    index = json.loads(_snap(REPOS["wan5b"])["files"]["model_index.json"]["content"])
    assert hv.check_diffusers_index(json.dumps(index).encode(), prof) == []
    for edit in (
        {"_class_name": "FluxPipeline"},
        {"vae": ["diffusers", "AutoencoderKL"]},
        {"boundary_ratio": 1.5},
        {"boundary_ratio": "0.9"},
        {"expand_timesteps": "yes"},
        {"scheduler": ["my_pkg", "UniPCMultistepScheduler"]},
    ):
        bad = hv.check_diffusers_index(json.dumps(index | edit).encode(), prof)
        assert bad and all(r.code == "REMOTE_CODE" for r in bad), edit


def test_pickles_and_python_files_in_a_video_repository_are_never_staged() -> None:
    snap = copy.deepcopy(_snap(REPOS["wan5b"]))
    snap["api"]["siblings"] = [
        *snap["api"]["siblings"],
        {"rfilename": "pipeline.py", "size": 10, "blobId": "a" * 40},
        {"rfilename": "transformer/diffusion_pytorch_model.bin", "size": 10, "blobId": "b" * 40},
        {"rfilename": "text_encoder/model.ckpt", "size": 10, "blobId": "c" * 40},
    ]
    v = _vet(REPOS["wan5b"], snap, scan_review=REVIEW)
    assert v.refusals == []
    assert not [f.path for f in v.selected if f.path.endswith((".py", ".bin", ".ckpt"))]


def test_the_video_profile_sizes_headroom_larger_than_the_image_profile() -> None:
    video, image = hv.PROFILES[PROFILE], hv.DIFFUSERS_ASYNC
    assert video.headroom_ratio > image.headroom_ratio
    assert video.headroom_min_bytes > image.headroom_min_bytes
    # 38 GB of weights (7.6 GB of image headroom) fit one 48 GB GPU as an image model and need
    # several as a video model (11.4 GB of headroom).
    assert image.plan(38 * 10**9)[0] == "gpu"
    assert video.plan(38 * 10**9)[0] == "multi-gpu"


def test_minimax_h3_passes_on_the_first_80_gb_multi_gpu_type() -> None:
    v = _vet(REPOS["h3"], license_override=H3_LICENCE)
    assert v.refusals == [], [r.as_dict() for r in v.refusals]
    # 144 GB would fit the 192 GB g6e.12xlarge by total memory, but its GPUs (48 GB) cannot hold
    # the 66 GB transformer or the 67 GB text encoder whole.
    assert (v.fit["instanceType"], v.fit["plan"], v.fit["gpuCount"]) == (
        "ml.p4de.24xlarge",
        "multi-gpu",
        8,
    )


def test_minimax_h3_stages_one_partition_and_never_the_original_checkpoints() -> None:
    names = [f.path for f in _vet(REPOS["h3"], license_override=H3_LICENCE).selected]
    assert not [n for n in names if n.startswith(("FL2VA/", "Ref2VA/", "transformer_ref/"))]
    assert not [n for n in names if n.endswith(".py")]
    assert (
        sum(1 for n in names if n.startswith("transformer/") and n.endswith(".safetensors")) == 14
    )
    assert {"processor/preprocessor_config.json", "audio_scheduler/scheduler_config.json"} <= set(
        names
    )


def test_minimax_h3_needs_its_licence_override() -> None:
    v = _vet(REPOS["h3"])
    assert [r.code for r in v.refusals] == ["LICENSE_OVERRIDE_REQUIRED"]


def test_a_modular_index_with_foreign_blocks_or_a_foreign_component_is_refused() -> None:
    index = json.loads(_snap(REPOS["h3"])["files"]["model_index.json"]["content"])
    prof = hv.PROFILES[PROFILE]
    assert hv.check_diffusers_index(json.dumps(index).encode(), prof) == []
    foreign = copy.deepcopy(index)
    foreign["_blocks_class_name"] = "OtherBlocks"
    assert hv.check_diffusers_index(json.dumps(foreign).encode(), prof)
    foreign = copy.deepcopy(index)
    foreign["vae"][1] = "AutoencoderKL"
    assert hv.check_diffusers_index(json.dumps(foreign).encode(), prof)
    foreign = copy.deepcopy(index)
    foreign["vae"][2]["auto_map"] = {"x": "y"}
    assert hv.check_diffusers_index(json.dumps(foreign).encode(), prof)
