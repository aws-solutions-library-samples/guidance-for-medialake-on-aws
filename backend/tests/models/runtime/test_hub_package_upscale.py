"""Generated Hub packages and vetting for the ``seedvr-async`` profile (SeedVR2 3B, 7B and 7B sharp)."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from models.runtime.driver_registry import load_registry
from models.runtime.errors import ErrorCode, StateError
from models.runtime.hf_catalog import IMPORT_PROFILES, PROFILE_TASKS
from models.runtime.hub_catalog import import_entry
from models.runtime.hub_package import (
    INSTANCES,
    PROFILES,
    SEEDVR_ASYNC,
    UPSCALE_MAX_FRAMES,
    UPSCALE_MAX_SCALE,
    UPSCALE_TASKS,
    generate_hub_package,
)
from models.runtime.manifest import ManifestError, load_model_package

REPO = "Comfy-Org/SeedVR2"
ROOT = Path(__file__).resolve().parents[4]
IMAGE = ROOT / "extensions" / "images" / "seedvr-serving" / "1.0.0"
GB = 10**9


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _hv() -> Any:
    return _load("hub_vetting_upscale_pin", ROOT / "scripts/model_runtime/hub_vetting.py")


def _snapshot() -> dict[str, Any]:
    e = import_entry(REPO, "3b")
    assert e is not None
    path = ROOT / f"extensions/models/hub-snapshots/{REPO}@{e.revision}.json"
    return json.loads(path.read_text())


def _vet(variant: str = "3b", **over: Any) -> Any:
    e = import_entry(REPO, variant)
    snap = _snapshot()
    args = {
        "repo": e.repo,
        "revision": e.revision,
        "profile": "seedvr-async",
        "api": snap["api"],
        "contents": {},
        "has_import_token": True,
        "only_files": [f.file for f in e.files],
    }
    args.update(over)
    return _hv().vet_hub_model(**args)


def _vetting() -> dict[str, Any]:
    e = import_entry(REPO, "3b")
    assert e is not None
    return {
        "repo": e.repo,
        "revision": e.revision,
        "profile": e.profile,
        "passed": True,
        "license": e.license,
        "weightBytes": sum(f.size for f in e.files),
        "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
        "fit": {"instanceType": "ml.g6e.xlarge"},
        "upscale": {"family": "seedvr2"},
    }


def _generate(**over: Any) -> dict[str, Any]:
    v = over.pop("vetting", None) or _vetting()
    args = {
        "repo": v["repo"],
        "revision": v["revision"],
        "variant": "3b",
        "profile": "seedvr-async",
        "vetting": v,
    }
    args.update(over)
    return generate_hub_package(**args)


# --- The profile equals the vetting profile ---------------------------------


def test_the_profile_is_registered_in_all_three_places() -> None:
    assert "seedvr-async" in IMPORT_PROFILES
    assert PROFILE_TASKS["seedvr-async"] == ("video-to-video",)
    assert PROFILES["seedvr-async"] is SEEDVR_ASYNC
    assert "seedvr-async" in _hv().PROFILES
    assert SEEDVR_ASYNC.capability == "upscale"


def test_instances_and_headroom_equal_the_vetting_profile() -> None:
    vet = _hv().SEEDVR_ASYNC
    assert tuple(n for n, _ in vet.instances) == SEEDVR_ASYNC.instance_types
    assert all(INSTANCES[n].vram_bytes == mem for n, mem in vet.instances)
    assert (vet.headroom_ratio, vet.headroom_min_bytes) == (
        SEEDVR_ASYNC.headroom_ratio,
        SEEDVR_ASYNC.headroom_min_bytes,
    )
    assert vet.upscale_family == "seedvr2"


def test_the_image_the_profile_names_exists_and_is_amd64() -> None:
    assert (ROOT / SEEDVR_ASYNC.image_ref / "image-manifest.json").is_file()
    manifest = json.loads((ROOT / SEEDVR_ASYNC.image_ref / "image-manifest.json").read_text())
    assert manifest["image_id"] == "seedvr-serving"
    assert manifest["build"]["platform"] == "linux/amd64" == f"linux/{SEEDVR_ASYNC.architecture}"


def test_the_package_limits_equal_the_servers() -> None:
    sys.path.insert(0, str(IMAGE / "src"))
    serve = _load("seedvr_serve_pin", IMAGE / "src" / "serve.py")
    assert tuple(serve.TASKS) == UPSCALE_TASKS
    assert serve.MAX_FRAMES == UPSCALE_MAX_FRAMES
    assert serve.MAX_SCALE == UPSCALE_MAX_SCALE
    assert SEEDVR_ASYNC.invocation_timeout_seconds == 3600


# --- Fit --------------------------------------------------------------------


def test_a_24_gb_gpu_is_not_offered_but_the_48_gb_ones_and_larger_are() -> None:
    w = 7_285_593_150
    assert SEEDVR_ASYNC.fit_instance(w) == "ml.g6e.xlarge"
    choices = SEEDVR_ASYNC.instance_choices(w)
    assert choices[0] == "ml.g6e.xlarge"
    assert set(choices) == {
        "ml.g6e.xlarge",
        "ml.g6e.2xlarge",
        "ml.g6e.8xlarge",
        "ml.g6e.16xlarge",
        "ml.p5.4xlarge",
        "ml.p4de.24xlarge",
    }
    assert "ml.g5.2xlarge" not in choices


# --- Vetting ----------------------------------------------------------------


def test_the_committed_snapshot_vets_and_selects_exactly_the_two_files() -> None:
    v = _vet()
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert sorted(f.path for f in v.selected) == [
        "diffusion_models/seedvr2_3b_fp16.safetensors",
        "vae/ema_vae_fp16.safetensors",
    ]
    assert v.license == "Apache-2.0" and not v.gated
    assert v.fit["instanceType"] == "ml.g6e.xlarge"
    assert v.as_dict()["upscale"] == {"family": "seedvr2"}


def test_the_repository_carries_other_variants_that_are_not_selected() -> None:
    siblings = {s["rfilename"] for s in _snapshot()["api"]["siblings"]}
    assert "diffusion_models/seedvr2_7b_fp16.safetensors" in siblings  # present, not staged
    assert not any(f.path.startswith("diffusion_models/seedvr2_7b") for f in _vet().selected)


@pytest.mark.parametrize(
    ("variant", "dit"),
    [
        ("7b", "diffusion_models/seedvr2_7b_fp16.safetensors"),
        ("7b-sharp", "diffusion_models/seedvr2_7b_sharp_fp16.safetensors"),
    ],
)
def test_the_7b_variants_stage_their_own_dit_and_the_shared_vae(variant: str, dit: str) -> None:
    v = _vet(variant)
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert sorted(f.path for f in v.selected) == [dit, "vae/ema_vae_fp16.safetensors"]
    assert v.weight_bytes == 16_480_583_960 + 501_324_814
    assert v.license == "Apache-2.0" and v.fit["instanceType"] == "ml.g6e.xlarge"


def test_the_catalog_pins_the_7b_files_to_the_hubs_hashes() -> None:
    by_name = {f["rfilename"]: f for f in _snapshot()["api"]["siblings"]}
    for variant in ("7b", "7b-sharp"):
        e = import_entry(REPO, variant)
        assert e is not None and e.revision == import_entry(REPO, "3b").revision
        for f in e.files:
            assert (f.size, f.sha256) == (by_name[f.file]["size"], by_name[f.file]["lfs"]["sha256"])


def test_the_entry_must_name_exactly_one_dit() -> None:
    both = [
        "diffusion_models/seedvr2_3b_fp16.safetensors",
        "diffusion_models/seedvr2_7b_fp16.safetensors",
    ]
    for named in ([], both):
        v = _vet(only_files=[*named, "vae/ema_vae_fp16.safetensors"])
        assert not v.passed and "FILE_NOT_ALLOWED" in {r.code for r in v.refusals}


def test_a_7b_that_does_not_fit_a_24_gb_gpu_does_fit_a_48_gb_one() -> None:
    w = 16_480_583_960 + 501_324_814
    assert SEEDVR_ASYNC.fit_instance(w) == "ml.g6e.xlarge"
    assert w + SEEDVR_ASYNC.headroom_min_bytes < 48 * GB


@pytest.mark.parametrize(
    "gone", ["diffusion_models/seedvr2_3b_fp16.safetensors", "vae/ema_vae_fp16.safetensors"]
)
def test_a_missing_checkpoint_refuses(gone: str) -> None:
    api = copy.deepcopy(_snapshot()["api"])
    api["siblings"] = [s for s in api["siblings"] if s["rfilename"] != gone]
    v = _vet(api=api)
    assert not v.passed and {r.code for r in v.refusals} & {"FILE_MISSING", "PICKLE_ONLY"}


def test_a_pickle_only_copy_is_refused() -> None:
    api = copy.deepcopy(_snapshot()["api"])
    api["siblings"] = [{"rfilename": "seedvr2_ema_3b.pth", "size": 13_566_090_228}]
    v = _vet(api=api)
    assert not v.passed and "PICKLE_ONLY" in {r.code for r in v.refusals}


def test_a_non_apache_licence_is_refused() -> None:
    api = copy.deepcopy(_snapshot()["api"])
    api["cardData"] = {**api["cardData"], "license": "cc-by-nc-4.0"}
    api["tags"] = [t for t in api.get("tags", []) if not t.startswith("license:")]
    v = _vet(api=api)
    assert not v.passed


# --- The generated package --------------------------------------------------


def test_the_package_declares_the_upscale_contract_and_loads() -> None:
    package = load_model_package(_generate(), load_registry()).package
    assert package.metadata.capability == "upscale"
    assert package.metadata.license == "Apache-2.0"
    up = package.spec.upscale
    assert up is not None and up.family == "seedvr2"
    assert up.tasks == list(UPSCALE_TASKS) and up.max_frames == 240 and up.max_scale == 4
    (ref,) = package.spec.runtime.drivers
    assert ref.driver == "sagemaker-async"
    assert ref.config["instance_types"] == ["ml.g6e.xlarge"]
    assert ref.config["invocation_timeout_seconds"] == 3600
    assert package.spec.images[0].ref == "extensions/images/seedvr-serving/1.0.0"
    assert package.spec.billing.basis == "instance_hour"
    assert sorted(w.path for w in package.spec.weights) == [
        "diffusion_models/seedvr2_3b_fp16.safetensors",
        "vae/ema_vae_fp16.safetensors",
    ]


def test_a_pool_of_instances_is_accepted_and_a_24_gb_one_is_not() -> None:
    pool = ["ml.g6e.xlarge", "ml.p4de.24xlarge"]
    config = _generate(instance_types=pool)["spec"]["runtime"]["drivers"][0]["config"]
    assert config["instance_types"] == pool
    with pytest.raises(StateError) as exc:
        _generate(instance_types=["ml.g6e.xlarge", "ml.g5.2xlarge"])
    assert exc.value.code == ErrorCode.INSTANCE_NOT_ALLOWED


def test_a_package_needs_the_family_vetting_read() -> None:
    v = _vetting()
    del v["upscale"]
    with pytest.raises(StateError) as exc:
        _generate(vetting=v)
    assert exc.value.code == ErrorCode.PREFLIGHT_MISMATCH


def test_the_loader_refuses_an_upscale_spec_it_does_not_know() -> None:
    manifest = _generate()
    bad = copy.deepcopy(manifest)
    bad["spec"]["upscale"]["family"] = "other"
    with pytest.raises(ManifestError):
        load_model_package(bad, load_registry())
    bad = copy.deepcopy(manifest)
    bad["spec"]["upscale"]["tasks"] = ["text-to-video"]
    with pytest.raises(ManifestError):
        load_model_package(bad, load_registry())
