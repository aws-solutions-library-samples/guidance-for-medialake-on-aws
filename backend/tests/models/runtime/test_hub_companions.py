"""Catalog ``companions:``: a ControlNet staged beside its base model as one installable."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from models.runtime.driver_registry import load_registry
from models.runtime.errors import ErrorCode, StateError
from models.runtime.hf_catalog import SCAN_REVIEW_OWNERS, ImportModel
from models.runtime.hub_catalog import entry_digest, import_entry
from models.runtime.hub_package import generate_hub_package
from models.runtime.manifest import load_model_package

REPO = "black-forest-labs/FLUX.1-schnell"
CN = "Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0"
CN_SHA = "5d700aaad96c5ddcdf8a38ef9b22a82aac2c38e5"
CN_FILES = [
    {
        "file": "config.json",
        "sha256": "1" * 64,
        "size": 385,
        "lfs": False,
        "git_sha1": "6eaa501c746ccff5c83104315826ed48f510e49c",
    },
    {
        "file": "diffusion_pytorch_model.safetensors",
        "sha256": "9d03f63f36206bab2f36aed5cfedc8693c2881397534e9d5f9ae9a0a41362517",
        "size": 4_281_779_224,
        "lfs": True,
    },
]


def _entry_data(**over: Any) -> dict[str, Any]:
    base = import_entry(REPO)
    assert base is not None
    data = base.model_dump(mode="json", exclude_none=True)
    data["license"] = "Apache-2.0"
    data["companions"] = [
        {
            "repo": CN,
            "revision": CN_SHA,
            "mount": "controlnet",
            "license": "Apache-2.0",
            "files": copy.deepcopy(CN_FILES),
        }
    ]
    data.update(over)
    return data


def test_an_entry_with_a_companion_validates_and_lists_all_its_files() -> None:
    e = ImportModel.model_validate(_entry_data())
    assert [c.mount for c in e.companions] == ["controlnet"]
    assert len(e.all_files) == len(e.files) + 2


def test_an_entry_without_companions_keeps_its_digest() -> None:
    e = import_entry(REPO)
    assert e is not None and e.companions == []
    with_none = ImportModel.model_validate(_entry_data(companions=[]))
    assert entry_digest(with_none) == entry_digest(e)
    assert entry_digest(ImportModel.model_validate(_entry_data())) != entry_digest(e)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["companions"][0].update(mount="lora"), "takes no companions of kind lora"),
        (lambda d: d["companions"][0].update(revision="main"), "40-character"),
        (lambda d: d["companions"][0].update(license="MIT"), "the model Apache-2.0"),
        (lambda d: d["companions"][0].update(repo=REPO), "cannot be the model itself"),
        (
            lambda d: d["companions"].append(copy.deepcopy(d["companions"][0])),
            "mount is used twice",
        ),
        (lambda d: d.update(profile="sam-async", task="mask-generation"), "takes no companions"),
        (lambda d: d["companions"][0]["files"].append(CN_FILES[0]), "listed twice"),
        (
            lambda d: d["files"].append({**CN_FILES[0], "file": "controlnet/config.json"}),
            "collides",
        ),
        (
            lambda d: d["companions"][0].update(
                scan_review={"decision": "d", "reviewer": "r", "mr": "m"}, repo="someone/else"
            ),
            "scan_review is allowed only",
        ),
    ],
)
def test_companion_rules(mutate, message: str) -> None:
    data = _entry_data()
    mutate(data)
    with pytest.raises((ValidationError, ValueError), match=message):
        ImportModel.model_validate(data)


def test_the_controlnet_publishers_may_carry_a_scan_review() -> None:
    assert {"InstantX", "Shakker-Labs"} <= SCAN_REVIEW_OWNERS


def _vetting(entry: ImportModel) -> dict[str, Any]:
    return {
        "repo": entry.repo,
        "revision": entry.revision,
        "profile": entry.profile,
        "passed": True,
        "license": entry.license,
        "weightBytes": 33_720_953_870 + 4_281_779_224,
        "files": [f.model_dump(mode="json", exclude_none=True) for f in entry.files],
        "companions": [
            {
                "repo": c.repo,
                "revision": c.revision,
                "mount": c.mount,
                "license": c.license,
                "weightBytes": 4_281_779_224,
                "files": [f.model_dump(mode="json", exclude_none=True) for f in c.files],
            }
            for c in entry.companions
        ],
    }


def _generate(entry: ImportModel, vetting: dict[str, Any] | None = None) -> dict[str, Any]:
    return generate_hub_package(
        repo=entry.repo,
        revision=entry.revision,
        variant="controlnet-union",
        profile=entry.profile,
        vetting=vetting or _vetting(entry),
    )


def test_the_package_stages_the_companion_under_its_mount_from_its_own_repository() -> None:
    entry = ImportModel.model_validate(_entry_data(variant="controlnet-union"))
    manifest = _generate(entry)
    weights = {w["path"]: w for w in manifest["spec"]["weights"]}
    cn = weights["controlnet/diffusion_pytorch_model.safetensors"]
    assert cn["upstream"]["url"] == (
        f"https://huggingface.co/Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0/resolve/{CN_SHA}"
        "/diffusion_pytorch_model.safetensors"
    )
    assert cn["sha256"] == CN_FILES[1]["sha256"] and cn["size"] == 4_281_779_224
    assert weights["controlnet/config.json"]["upstream"]["url"].endswith(f"/{CN_SHA}/config.json")
    base = weights["transformer/config.json"]
    assert f"/black-forest-labs/FLUX.1-schnell/resolve/{entry.revision}/" in base["upstream"]["url"]
    assert f"with {CN} at {CN_SHA[:12]}" in manifest["metadata"]["description"]
    load_model_package(manifest, load_registry())  # the registry accepts the mounted paths
    assert manifest["metadata"]["source"]["repo"] == REPO


def test_a_package_without_companions_is_unchanged() -> None:
    e = import_entry(REPO)
    assert e is not None
    plain = generate_hub_package(
        repo=REPO,
        revision=e.revision,
        variant="default",
        profile=e.profile,
        vetting={
            "repo": REPO,
            "revision": e.revision,
            "profile": e.profile,
            "passed": True,
            "license": e.license,
            "weightBytes": 33_720_953_870,
            "files": [f.model_dump(mode="json", exclude_none=True) for f in e.files],
        },
    )
    assert not any(w["path"].startswith("controlnet/") for w in plain["spec"]["weights"])


@pytest.mark.parametrize(
    "mutate",
    [
        lambda v: v["companions"][0].update(mount="other"),
        lambda v: v["companions"].append(copy.deepcopy(v["companions"][0])),
        lambda v: v["companions"][0]["files"][1].update(sha256="nope"),
        lambda v: v["companions"][0].update(repo="not a repo"),
    ],
)
def test_an_unusable_companion_in_the_vetting_result_is_refused(mutate) -> None:
    entry = ImportModel.model_validate(_entry_data())
    v = _vetting(entry)
    mutate(v)
    with pytest.raises(StateError) as exc:
        _generate(entry, v)
    assert exc.value.code in {ErrorCode.PREFLIGHT_MISMATCH, ErrorCode.HASH_MISMATCH}


def test_the_shipped_controlnet_entries_install_as_one_model_with_the_right_instances() -> None:
    from models.runtime.api.models import HubCatalogEntryResponse  # noqa: PLC0415

    pro = import_entry("black-forest-labs/FLUX.1-dev", "controlnet-union-pro-2")
    union = import_entry("black-forest-labs/FLUX.1-dev", "controlnet-union")
    plain = import_entry("black-forest-labs/FLUX.1-dev")
    assert pro and union and plain and plain.companions == []
    assert [c.repo for c in pro.companions] == [CN]
    assert [c.mount for c in union.companions] == ["controlnet"]
    r_plain = HubCatalogEntryResponse.from_entry(plain, None)
    r_pro = HubCatalogEntryResponse.from_entry(pro, None)
    r_union = HubCatalogEntryResponse.from_entry(union, None)
    # 33.7 GB: one L40S. + 4.3 GB (Pro 2.0): still one. + 6.6 GB (InstantX): split across GPUs.
    assert r_plain.instance_type == "ml.g6e.xlarge"
    assert r_pro.instance_type == "ml.g6e.xlarge"
    assert r_union.instance_type is None and "ml.p4d.24xlarge" in r_union.instance_choices
    assert {"ml.g6e.12xlarge", "ml.g6e.24xlarge", "ml.p4de.24xlarge"} <= set(
        r_union.instance_choices
    )
    assert r_pro.companions[0].repo == CN and r_pro.size_bytes > r_plain.size_bytes
    assert r_pro.file_count == r_plain.file_count + 2


def test_the_shipped_turbo_entry_is_the_h3_base_plus_one_pinned_lora() -> None:
    from models.runtime.api.models import HubCatalogEntryResponse  # noqa: PLC0415

    base = import_entry("MiniMaxAI/MiniMax-H3")
    turbo = import_entry("MiniMaxAI/MiniMax-H3", "turbo")
    assert base and turbo and base.companions == []
    assert [(c.repo, c.mount) for c in turbo.companions] == [("lightx2v/Minimax-h3-Turbo", "lora")]
    lora = turbo.companions[0]
    assert [f.file for f in lora.files] == [
        "minimax_h3_fl2v_turbo_8step_v1.2_768p_bf16.safetensors"
    ]
    assert (
        lora.files[0].sha256 == "4c94278f9207209c193efd489e89c992d225e3fb3986c3658cf992c1e51f7b39"
    )
    assert turbo.files == base.files and turbo.license == lora.license
    assert "lightx2v" in SCAN_REVIEW_OWNERS
    r_base = HubCatalogEntryResponse.from_entry(base, None)
    r_turbo = HubCatalogEntryResponse.from_entry(turbo, None)
    assert r_turbo.size_bytes == r_base.size_bytes + lora.files[0].size
    assert r_turbo.instance_choices == r_base.instance_choices


def test_a_lora_companion_is_only_for_a_video_profile() -> None:
    data = _entry_data()
    data["companions"][0].update(mount="lora")
    with pytest.raises((ValidationError, ValueError), match="takes no companions of kind lora"):
        ImportModel.model_validate(data)
