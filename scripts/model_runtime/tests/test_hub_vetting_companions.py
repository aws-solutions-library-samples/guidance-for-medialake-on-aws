"""ControlNet companions, duplicate weight sets, excluded folders and multi-GPU fit.

Synthetic Hub responses only: no network, no snapshot. They pin the rules that the gated FLUX.1
[dev] + ControlNet, FLUX.2 [dev] and LTX-2.5 entries rely on.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("hub_vetting_companions", HERE / "hub_vetting.py")
assert _spec is not None and _spec.loader is not None
hv = importlib.util.module_from_spec(_spec)
sys.modules["hub_vetting_companions"] = hv
_spec.loader.exec_module(hv)

SHA = "a" * 40
GB = 10**9
OVERRIDE = hv.LicenseOverride("flux-1-dev-non-commercial-license", "LicenseRef-FLUX-1-dev-Non-Commercial", "d", "r", "m")
REVIEW = hv.ScanReview("d", "r", "m")


def _lfs(path: str, size: int) -> dict:
    return {
        "rfilename": path,
        "size": size,
        "blobId": "b" * 40,
        "lfs": {"sha256": "c" * 64, "size": size},
    }


def _plain(path: str, size: int = 400) -> dict:
    return {"rfilename": path, "size": size, "blobId": "d" * 40}


def _api(repo: str, siblings: list[dict], scans_done: bool = True, license_: str = "other") -> dict:
    return {
        "id": repo,
        "sha": SHA,
        "private": False,
        "gated": False,
        "library_name": "diffusers",
        "cardData": {"license": license_},
        "securityRepoStatus": {"scansDone": scans_done, "filesWithIssues": []},
        "siblings": siblings,
    }


def _controlnet(repo: str = "Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0", **cfg):
    config = {"_class_name": "FluxControlNetModel", "num_mode": None} | cfg
    api = _api(
        repo,
        [
            _plain("config.json"),
            _lfs("diffusion_pytorch_model.safetensors", 4_281_779_224),
            _plain("controlnet_flux.py"),
            _plain("README.md"),
        ],
    )
    return api, {"config.json": json.dumps(config).encode()}


def _vet_cn(repo: str, api: dict, contents: dict, **kw):
    return hv.vet_companion(
        repo=repo,
        revision=SHA,
        mount="controlnet",
        api=api,
        contents=contents,
        has_import_token=True,
        license_override=kw.pop("license_override", OVERRIDE),
        **kw,
    )


def test_a_controlnet_companion_stages_its_config_and_weights_only() -> None:
    repo = "Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0"
    api, contents = _controlnet(repo)
    v = _vet_cn(repo, api, contents)
    assert v.refusals == []
    assert [f.path for f in v.selected] == ["config.json", "diffusion_pytorch_model.safetensors"]
    assert v.weight_bytes == 4_281_779_224
    assert v.license == "LicenseRef-FLUX-1-dev-Non-Commercial"


def test_a_controlnet_class_off_the_list_or_a_bad_mode_count_is_refused() -> None:
    repo = "InstantX/FLUX.1-dev-Controlnet-Union"
    api, contents = _controlnet(repo, _class_name="SomethingElse")
    assert "REMOTE_CODE" in [r.code for r in _vet_cn(repo, api, contents).refusals]
    api, contents = _controlnet(repo, num_mode=0)
    assert "num_mode" in " ".join(r.message for r in _vet_cn(repo, api, contents).refusals)
    api, contents = _controlnet(repo, num_mode=10)
    assert _vet_cn(repo, api, contents).refusals == []


def test_an_incomplete_scan_needs_a_review_and_the_owner_on_the_list() -> None:
    repo = "InstantX/FLUX.1-dev-Controlnet-Union"
    api, contents = _controlnet(repo)
    api["securityRepoStatus"] = {"scansDone": False, "filesWithIssues": []}
    assert "SECURITY_SCAN" in [r.code for r in _vet_cn(repo, api, contents).refusals]
    assert _vet_cn(repo, api, contents, scan_review=REVIEW).refusals == []
    other = "someone/FLUX.1-dev-ControlNet"
    api2, contents2 = _controlnet(other)
    api2["securityRepoStatus"] = {"scansDone": False, "filesWithIssues": []}
    codes = [r.code for r in _vet_cn(other, api2, contents2, scan_review=REVIEW).refusals]
    assert "SECURITY_SCAN" in codes and "LICENSE_NOT_ALLOWED" in codes


def test_a_flagged_controlnet_file_is_refused_even_with_a_review() -> None:
    repo = "InstantX/FLUX.1-dev-Controlnet-Union"
    api, contents = _controlnet(repo)
    api["securityRepoStatus"] = {
        "scansDone": False,
        "filesWithIssues": [{"path": "diffusion_pytorch_model.safetensors"}],
    }
    assert "SECURITY_SCAN" in [r.code for r in _vet_cn(repo, api, contents, scan_review=REVIEW).refusals]


def test_a_controlnet_with_a_pickle_only_is_refused() -> None:
    repo = "InstantX/FLUX.1-dev-Controlnet-Union"
    api, contents = _controlnet(repo)
    api["siblings"] = [_plain("config.json"), _lfs("diffusion_pytorch_model.bin", 10 * GB)]
    assert "PICKLE_ONLY" in [r.code for r in _vet_cn(repo, api, contents).refusals]


def test_an_unknown_companion_kind_is_refused() -> None:
    v = hv.vet_companion(repo="a/b", revision=SHA, mount="embedding", api={})
    assert [r.code for r in v.refusals] == ["FILE_NOT_ALLOWED"]


def test_companion_weights_count_towards_the_base_fit() -> None:
    # 36 GB of FLUX.1 [dev] weights fit a 48 GB L40S with 20 % headroom (43.2); 6.6 GB more
    # (the InstantX union) do not (51.1), so the model is split across GPUs.
    siblings = [
        _plain("model_index.json"),
        _plain("scheduler/scheduler_config.json"),
        _lfs("transformer/diffusion_pytorch_model.safetensors", 36 * GB),
    ]
    api = _api("black-forest-labs/FLUX.1-dev", siblings)
    index = json.dumps(
        {
            "_class_name": "FluxPipeline",
            "scheduler": ["diffusers", "FlowMatchEulerDiscreteScheduler"],
            "transformer": ["diffusers", "FluxTransformer2DModel"],
        }
    ).encode()

    def vet(extra: int):
        return hv.vet_hub_model(
            repo="black-forest-labs/FLUX.1-dev",
            revision=SHA,
            profile="diffusers-async",
            api=api,
            contents={"model_index.json": index},
            has_import_token=True,
            license_override=OVERRIDE,
            extra_weight_bytes=extra,
        )

    alone, with_cn = vet(0), vet(6_603_953_920)
    assert alone.refusals == [] and alone.fit["plan"] == "gpu"
    assert with_cn.refusals == [] and with_cn.weight_bytes == 36 * GB + 6_603_953_920
    assert with_cn.fit["plan"] == "multi-gpu"


def test_duplicate_weight_sets_beside_an_index_are_pruned() -> None:
    index = {"weight_map": {"a": "diffusion_pytorch_model-00001-of-00002.safetensors", "b": "diffusion_pytorch_model-00002-of-00002.safetensors"}}
    selected = [
        hv.SelectedFile("transformer/diffusion_pytorch_model.safetensors.index.json", 10, False, None, SHA),
        hv.SelectedFile("transformer/diffusion_pytorch_model-00001-of-00002.safetensors", 5, True, "c" * 64, ""),
        hv.SelectedFile("transformer/diffusion_pytorch_model-00002-of-00002.safetensors", 5, True, "c" * 64, ""),
        hv.SelectedFile("transformer/diffusion_pytorch_model-00001-of-00008.safetensors", 2, True, "c" * 64, ""),
        hv.SelectedFile("vae/diffusion_pytorch_model.safetensors", 1, True, "c" * 64, ""),
    ]
    kept = hv.prune_unreferenced_weights(
        selected, {"transformer/diffusion_pytorch_model.safetensors.index.json": json.dumps(index).encode()}
    )
    assert [f.path for f in kept] == [
        "transformer/diffusion_pytorch_model.safetensors.index.json",
        "transformer/diffusion_pytorch_model-00001-of-00002.safetensors",
        "transformer/diffusion_pytorch_model-00002-of-00002.safetensors",
        "vae/diffusion_pytorch_model.safetensors",
    ]
    assert hv.prune_unreferenced_weights(selected, {}) == selected


def test_the_video_profile_skips_transformer_full_and_the_loose_lora() -> None:
    siblings = [
        _plain("model_index.json"),
        _plain("tokenizer/tokenizer.json"),
        _plain("transformer/config.json"),
        _lfs("transformer/diffusion_pytorch_model-00001-of-00001.safetensors", 38 * GB),
        _plain("transformer/diffusion_pytorch_model.safetensors.index.json"),
        _plain("transformer_full/config.json"),
        _lfs("transformer_full/diffusion_pytorch_model-00001-of-00001.safetensors", 38 * GB),
        _plain("transformer_full/diffusion_pytorch_model.safetensors.index.json"),
        _lfs("ltx-2.5-22b-distilled-lora-450-bf16.safetensors", 9 * GB),
        _lfs("prompt_enhancer/model-00001-of-00001.safetensors", 10 * GB),
        _plain("prompt_enhancer/model.safetensors.index.json"),
        _plain("prompt_enhancer/config.json"),
        _lfs("duration_head/diffusion_pytorch_model.safetensors", 4_000_000),
        _plain("duration_head/config.json"),
        _plain("processor/processor_config.json"),
        _lfs("processor/tokenizer.json", 32_000_000),
        _lfs("latent_upsampler/diffusion_pytorch_model.safetensors", 1 * GB),
    ]
    selected, _ = hv.select_files(siblings, hv.PROFILES["diffusers-video-async"])
    names = {f.path for f in selected}
    assert not any(n.startswith("transformer_full/") for n in names)
    assert "ltx-2.5-22b-distilled-lora-450-bf16.safetensors" not in names
    assert "latent_upsampler/diffusion_pytorch_model.safetensors" not in names
    for kept in (
        "transformer/diffusion_pytorch_model-00001-of-00001.safetensors",
        "prompt_enhancer/model-00001-of-00001.safetensors",
        "duration_head/diffusion_pytorch_model.safetensors",
        "processor/processor_config.json",
        "processor/tokenizer.json",
    ):
        assert kept in names


@pytest.mark.parametrize("profile", ["diffusers-async", "diffusers-video-async"])
def test_the_80_gb_eight_gpu_instances_are_multi_gpu_choices(profile: str) -> None:
    names = {name: (per_gpu, count) for name, per_gpu, count, _ in hv.PROFILES[profile].multi_gpu_instances}
    assert names["ml.p4de.24xlarge"] == (80 * GB, 8)
    assert names["ml.p5.48xlarge"] == (80 * GB, 8)


def test_flux2_dev_is_admitted_on_every_requested_instance() -> None:
    # 64.45 + 48.1 + 0.34 GB: weights 112.9 GB, 135 GB with headroom.
    prof = hv.PROFILES["diffusers-async"]
    weights = 112_890_000_000
    plan, instance, limit, gpus = prof.plan(weights)
    assert plan == "multi-gpu" and limit >= weights * 1.2
    need = weights + prof.headroom(weights)
    fits = {n for n, per_gpu, count, _ in prof.multi_gpu_instances if need <= per_gpu * count}
    assert {
        "ml.p4de.24xlarge",
        "ml.p5.48xlarge",
        "ml.g6e.24xlarge",
        "ml.g6e.48xlarge",
        "ml.g6e.12xlarge",
    } <= fits


# ─── MiniMax-H3 Turbo: a LoRA adapter companion ───────────────────────────

TURBO = "lightx2v/Minimax-h3-Turbo"
H3_OVERRIDE = hv.LicenseOverride(
    "minimax-h3-community-license-agreement", "LicenseRef-MiniMax-H3-Community", "d", "r", "m"
)


def _turbo_api(scan: dict | None = None) -> dict:
    siblings = [_plain("README.md"), _plain("LICENSE")] + [
        _lfs(n, 1_383_677_808)
        for n in (
            hv.H3_LORA_FILE,
            "minimax_h3_fl2v_turbo_8step_v1.2_768p_comfyui_bf16.safetensors",
            "minimax_h3_fl2v_turbo_4step_v1.3_768p_bf16.safetensors",
            "minimax_h3_ref2v_turbo_8step_v1.1_768p_bf16.safetensors",
            "minimax_h3_fl2v_turbo_4step_v1.1_768p_fp8.safetensors",
        )
    ]
    api = _api(TURBO, siblings, license_="other") | {"library_name": "minimax-h3"}
    api["securityRepoStatus"] = scan
    return api


def _vet_turbo(api: dict, **kw):
    return hv.vet_companion(
        repo=TURBO, revision=SHA, mount="lora", api=api, contents={}, has_import_token=False, **kw
    )


def test_the_turbo_companion_stages_one_named_adapter_and_nothing_else() -> None:
    v = _vet_turbo(_turbo_api(), license_override=H3_OVERRIDE, scan_review=REVIEW)
    assert v.refusals == []
    assert [f.path for f in v.selected] == [hv.H3_LORA_FILE]
    assert v.license == "LicenseRef-MiniMax-H3-Community"


def test_the_turbo_scan_is_unreported_so_it_needs_a_review_and_the_publisher_on_the_list() -> None:
    assert "lightx2v" in hv.SCAN_REVIEW_OWNERS
    refusals = _vet_turbo(_turbo_api(), license_override=H3_OVERRIDE).refusals
    assert [r.code for r in refusals] == ["SECURITY_SCAN"]


def test_the_turbo_licence_is_scoped_to_the_base_and_the_adapter_repositories() -> None:
    scoped = hv.SCOPED_LICENSES["LicenseRef-MiniMax-H3-Community"]
    assert scoped == {"MiniMaxAI/MiniMax-H3", TURBO}


def test_a_turbo_repository_without_the_named_adapter_is_refused() -> None:
    api = _turbo_api()
    api["siblings"] = [s for s in api["siblings"] if s["rfilename"] != hv.H3_LORA_FILE]
    refusals = _vet_turbo(api, license_override=H3_OVERRIDE, scan_review=REVIEW).refusals
    assert "FILE_MISSING" in [r.code for r in refusals]
