"""``vet_hub_model`` against recorded Hub snapshots.

The FLUX.1-schnell snapshot is the real ``?blobs=true&securityStatus=true`` response at commit
741f7c3c, trimmed to the fields vetting reads. Each refusal case mutates a copy of it, so every
test starts from a response the Hub actually returned.
"""

from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import json
import struct
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("hub_vetting", HERE / "hub_vetting.py")
assert _spec is not None and _spec.loader is not None
hv = importlib.util.module_from_spec(_spec)
sys.modules["hub_vetting"] = hv
_spec.loader.exec_module(hv)

REPO_ROOT = HERE.parents[1]
SNAPSHOTS = REPO_ROOT / "extensions" / "models" / "hub-snapshots"
FLUX = (
    SNAPSHOTS
    / "black-forest-labs"
    / "FLUX.1-schnell@741f7c3ce8b383c54771c7003378a50191e9efe9.json"
)
REPO = "black-forest-labs/FLUX.1-schnell"
SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"


@pytest.fixture
def snap() -> dict:
    return json.loads(FLUX.read_text())


def _contents(snap: dict) -> dict[str, bytes]:
    return {
        k: v["content"].encode() for k, v in snap["files"].items() if "content" in v
    }


def _vet(snap: dict, **kw) -> hv.Vetting:
    args = {
        "repo": REPO,
        "revision": SHA,
        "profile": "diffusers-async",
        "api": snap["api"],
        "contents": _contents(snap),
        "has_import_token": True,
    }
    args.update(kw)
    return hv.vet_hub_model(**args)


def _codes(v: hv.Vetting) -> list[str]:
    return [r.code for r in v.refusals]


def _sibling(snap: dict, path: str) -> dict:
    (s,) = [s for s in snap["api"]["siblings"] if s["rfilename"] == path]
    return s


# ── the recorded snapshot passes ──────────────────────────────────────────


def test_the_recorded_flux_schnell_snapshot_passes_with_the_import_token(snap) -> None:
    v = _vet(snap)
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert v.license == "Apache-2.0" and v.gated
    paths = {f.path for f in v.selected}
    # the diffusers layout only: no single-file checkpoint, no README, no sample image
    assert "flux1-schnell.safetensors" not in paths and "ae.safetensors" not in paths
    assert "README.md" not in paths and "schnell_grid.jpeg" not in paths
    assert {"model_index.json", "vae/diffusion_pytorch_model.safetensors"} <= paths
    assert (
        len([p for p in paths if p.startswith("transformer/diffusion_pytorch_model-")])
        == 3
    )
    # every LFS file carries its SHA-256; every other file its blob SHA-1
    assert all(f.sha256 for f in v.selected if f.lfs)
    assert all(len(f.git_sha1) == 40 for f in v.selected if not f.lfs)
    # about 31.4 GiB of weights fits 48 GB with the 20 % headroom
    assert 33_000_000_000 < v.weight_bytes < 34_000_000_000
    assert v.fit["weightBytes"] + v.fit["headroomBytes"] <= v.fit["limitBytes"]


def test_the_snapshot_model_index_matches_its_recorded_blob_id(snap) -> None:
    content = snap["files"]["model_index.json"]["content"].encode()
    f = hv.SelectedFile(
        "model_index.json",
        len(content),
        False,
        None,
        _sibling(snap, "model_index.json")["blobId"],
    )
    assert hv.verify_file(f, content) == snap["files"]["model_index.json"]["sha256"]


def test_the_result_is_json_serializable_and_names_the_rules_version(snap) -> None:
    out = json.loads(json.dumps(_vet(snap).as_dict()))
    assert out["rulesVersion"] == hv.RULES_VERSION and out["passed"] is True


# ── one refusal per rule ──────────────────────────────────────────────────


def test_a_pickle_only_selection_is_refused(snap) -> None:
    api = snap["api"]
    api["siblings"] = [
        s for s in api["siblings"] if not s["rfilename"].endswith(".safetensors")
    ] + [
        {
            "rfilename": "transformer/diffusion_pytorch_model.bin",
            "blobId": "a" * 40,
            "size": 10,
            "lfs": {"sha256": "b" * 64, "size": 10},
        }
    ]
    assert "PICKLE_ONLY" in _codes(_vet(snap))


def test_an_unknown_file_matching_a_weight_pattern_is_refused(snap) -> None:
    snap["api"]["siblings"].append(
        {
            "rfilename": "transformer/model.safetensors.zip",
            "blobId": "c" * 40,
            "size": 5,
            "lfs": {"sha256": "d" * 64, "size": 5},
        }
    )
    # not a weight pattern match → ignored; a file matching a weight glob with a foreign suffix:
    snap["api"]["siblings"].append(
        {
            "rfilename": "vae/diffusion_pytorch_model.ckpt.safetensors.tmp",
            "blobId": "e" * 40,
            "size": 5,
        }
    )
    prof = hv.Profile(
        profile_id="t",
        weights=("vae/*",),
        files=("model_index.json",),
        required=("model_index.json",),
        diffusers_pipelines=hv.DIFFUSERS_ASYNC.diffusers_pipelines,
        diffusers_components=hv.DIFFUSERS_ASYNC.diffusers_components,
    )
    v = _vet(snap, profile=prof)
    assert "FILE_NOT_ALLOWED" in _codes(v)


def test_a_file_read_outside_the_selection_is_refused(snap) -> None:
    contents = _contents(snap) | {"README.md": b"# hi"}
    assert "FILE_NOT_ALLOWED" in _codes(_vet(snap, contents=contents))


def test_a_bad_safetensors_header_is_refused() -> None:
    with pytest.raises(hv.Refusal) as exc:
        hv.check_weight_header(
            "x.safetensors", struct.pack("<Q", 10) + b"not json!!", 100
        )
    assert exc.value.code == "WEIGHT_HEADER_INVALID"
    with pytest.raises(hv.Refusal):
        hv.check_weight_header(
            "x.safetensors", struct.pack("<Q", 2**40), 100
        )  # implausible length
    good = json.dumps(
        {"w": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}}
    ).encode()
    hv.check_weight_header(
        "x.safetensors", struct.pack("<Q", len(good)) + good, 8 + len(good) + 2
    )


def test_bad_gguf_and_onnx_headers_are_refused() -> None:
    hv.check_weight_header("m.gguf", b"GGUF" + struct.pack("<I", 3), 100)
    for path, head in (("m.gguf", b"GGML\x03\x00\x00\x00"), ("m.onnx", b"\xff\x00")):
        with pytest.raises(hv.Refusal) as exc:
            hv.check_weight_header(path, head, 100)
        assert exc.value.code == "WEIGHT_HEADER_INVALID"


def test_a_flagged_scan_is_refused(snap) -> None:
    snap["api"]["securityRepoStatus"] = {
        "scansDone": True,
        "filesWithIssues": [{"path": "vae/x.bin"}],
    }
    assert "SECURITY_SCAN" in _codes(_vet(snap))
    snap["api"]["securityRepoStatus"] = {"scansDone": False, "filesWithIssues": []}
    assert "SECURITY_SCAN" in _codes(_vet(snap))


def test_an_unmapped_license_is_refused(snap) -> None:
    snap["api"]["cardData"]["license"] = "flux-1-dev-non-commercial-license"
    assert "LICENSE_UNMAPPED" in _codes(_vet(snap))


def test_other_without_an_override_is_refused_and_with_one_passes(snap) -> None:
    snap["api"]["cardData"]["license"] = "other"
    assert "LICENSE_OVERRIDE_REQUIRED" in _codes(_vet(snap))
    override = hv.LicenseOverride(
        "Example License 1.0", "Apache-2.0", "equivalent to Apache-2.0", "legal", "!1"
    )
    v = _vet(snap, license_override=override)
    assert v.passed and v.license == "Apache-2.0"
    bad = hv.LicenseOverride("NC", "CC-BY-NC-4.0", "non-commercial", "legal", "!2")
    assert "LICENSE_NOT_ALLOWED" in _codes(_vet(snap, license_override=bad))


def test_a_gated_model_without_the_import_token_is_refused(snap) -> None:
    assert _codes(_vet(snap, has_import_token=False)) == ["GATED_NO_TOKEN"]
    snap["api"]["gated"] = False
    assert _vet(snap, has_import_token=False).passed


def test_an_auto_map_is_refused(snap) -> None:
    snap["api"]["config"]["auto_map"] = {"AutoModel": "modeling.Custom"}
    assert "REMOTE_CODE" in _codes(_vet(snap))


def test_an_auto_map_inside_a_selected_config_is_refused(snap) -> None:
    contents = _contents(snap) | {
        "transformer/config.json": json.dumps({"auto_map": {"x": "y.Z"}}).encode()
    }
    assert "REMOTE_CODE" in _codes(_vet(snap, contents=contents))


def test_a_selected_python_file_is_refused(snap) -> None:
    snap["api"]["siblings"].append(
        {"rfilename": "transformer/modeling.py", "blobId": "f" * 40, "size": 9}
    )
    prof = hv.Profile(
        "t",
        weights=hv.DIFFUSERS_ASYNC.weights,
        files=(*hv.DIFFUSERS_ASYNC.files, "*/*.py"),
        required=("model_index.json",),
        diffusers_pipelines=hv.DIFFUSERS_ASYNC.diffusers_pipelines,
        diffusers_components=hv.DIFFUSERS_ASYNC.diffusers_components,
    )
    assert "REMOTE_CODE" in _codes(_vet(snap, profile=prof))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("_class_name", "CustomPipeline"),
        ("transformer", ["my_lib", "Transformer"]),
        ("vae", "AutoencoderKL"),
    ],
)
def test_a_disallowed_diffusers_class_is_refused(snap, key, value) -> None:
    index = json.loads(snap["files"]["model_index.json"]["content"])
    index[key] = value
    contents = _contents(snap) | {"model_index.json": json.dumps(index).encode()}
    assert "REMOTE_CODE" in _codes(_vet(snap, contents=contents))


def test_an_oversized_model_is_refused_with_the_limit(snap) -> None:
    small = hv.Profile(
        "small-gpu",
        weights=hv.DIFFUSERS_ASYNC.weights,
        files=hv.DIFFUSERS_ASYNC.files,
        required=("model_index.json",),
        memory_bytes=24 * 10**9,
        headroom_ratio=0.2,
        headroom_min_bytes=6 * 10**9,
        diffusers_pipelines=hv.DIFFUSERS_ASYNC.diffusers_pipelines,
        diffusers_components=hv.DIFFUSERS_ASYNC.diffusers_components,
    )
    v = _vet(snap, profile=small)
    (r,) = [r for r in v.refusals if r.code == "DOES_NOT_FIT"]
    assert "24 GB" in r.message


def test_an_lfs_hash_mismatch_is_refused() -> None:
    f = hv.SelectedFile(
        "w.safetensors", 3, True, hashlib.sha256(b"abc").hexdigest(), "0" * 40
    )
    assert hv.verify_file(f, b"abc") == hashlib.sha256(b"abc").hexdigest()
    with pytest.raises(hv.Refusal) as exc:
        hv.verify_file(f, b"abd")
    assert exc.value.code == "HASH_MISMATCH"


def test_a_blob_sha1_mismatch_is_refused() -> None:
    blob = hashlib.sha1(b"blob 2\0{}").hexdigest()
    f = hv.SelectedFile("config.json", 2, False, None, blob)
    hv.verify_file(f, b"{}")
    with pytest.raises(hv.Refusal) as exc:
        hv.verify_file(f, b"[]")
    assert exc.value.code == "HASH_MISMATCH"
    with pytest.raises(hv.Refusal):
        hv.verify_file(f, b"{} ")  # size differs


def test_streaming_matches_one_shot() -> None:
    data = b"x" * 1000
    f = hv.SelectedFile(
        "tokenizer.json",
        len(data),
        False,
        None,
        hashlib.sha1(b"blob 1000\0" + data).hexdigest(),
    )
    v = hv.StreamingVerifier(f)
    for i in range(0, len(data), 7):
        v.update(data[i : i + 7])
    assert v.finish() == hv.verify_file(f, data)


@pytest.mark.parametrize(
    "repo",
    [
        "black-forest-labs",
        "a/b/c",
        "../x",
        "a/..",
        "a--b/c",
        "a..b/c",
        "a/b--c",
        "a/b c",
        "-a/b",
        "a/.b",
        "ä/b",
        "a/b?x=1",
        "a/b#c",
    ],
)
def test_an_invalid_repository_id_is_refused(snap, repo) -> None:
    assert _codes(_vet(snap, repo=repo)) == ["REPO_ID_INVALID"]


def test_a_branch_or_short_sha_is_refused(snap) -> None:
    for rev in ("main", SHA[:7], SHA.upper()):
        assert _codes(_vet(snap, revision=rev)) == ["REPO_ID_INVALID"]


def test_an_ambiguous_repository_id_the_hub_canonicalizes_is_refused(snap) -> None:
    # The Hub matches names case-insensitively and answers with the canonical id.
    assert _codes(_vet(snap, repo="Black-Forest-Labs/FLUX.1-schnell")) == [
        "REPO_ID_INVALID"
    ]


def test_the_api_path_encodes_owner_and_name_as_segments() -> None:
    assert hv.api_path(REPO, SHA) == (
        f"/api/models/black-forest-labs/FLUX.1-schnell/revision/{SHA}?blobs=true&securityStatus=true"
    )
    with pytest.raises(hv.Refusal):
        hv.api_path("a/../../etc", SHA)


def test_a_private_repository_is_refused(snap) -> None:
    snap["api"]["private"] = True
    assert "REPO_ID_INVALID" in _codes(_vet(snap))


def test_a_missing_model_index_is_refused(snap) -> None:
    snap["api"]["siblings"] = [
        s for s in snap["api"]["siblings"] if s["rfilename"] != "model_index.json"
    ]
    assert "FILE_MISSING" in _codes(_vet(snap, contents={}))


def test_an_unselected_shard_named_by_an_index_is_refused(snap) -> None:
    index = {
        "weight_map": {
            "a": "diffusion_pytorch_model-00001-of-00003.safetensors",
            "b": "extra.safetensors",
        }
    }
    contents = _contents(snap) | {
        "transformer/diffusion_pytorch_model.safetensors.index.json": json.dumps(
            index
        ).encode()
    }
    assert "FILE_NOT_ALLOWED" in _codes(_vet(snap, contents=contents))


@pytest.mark.parametrize(
    ("location", "ok"),
    [
        ("model.onnx_data", True),
        ("/etc/passwd", False),
        ("../model.onnx_data", False),
        ("sub/../model.onnx_data", False),
        ("s3://bucket/x", False),
        ("C:\\x", False),
        ("other.onnx_data", False),  # not selected
        ("", False),
    ],
)
def test_onnx_external_data_must_name_a_selected_relative_file(location, ok) -> None:
    refusals = hv.check_onnx_external_data(
        "onnx/model.onnx",
        [location],
        ["onnx/model.onnx", "onnx/model.onnx_data"],
        allowed=True,
    )
    assert (not refusals) is ok
    assert all(r.code == "ONNX_EXTERNAL_DATA_INVALID" for r in refusals)


def test_a_profile_may_forbid_onnx_external_data() -> None:
    (r,) = hv.check_onnx_external_data(
        "m.onnx", ["m.onnx_data"], ["m.onnx", "m.onnx_data"], allowed=False
    )
    assert r.code == "ONNX_EXTERNAL_DATA_INVALID"


def test_the_allowed_licenses_match_the_package_schema() -> None:
    src = (
        REPO_ROOT / "backend" / "src" / "models" / "runtime" / "manifest.py"
    ).read_text()
    for spdx in hv.ALLOWED_LICENSES:
        assert f'"{spdx}"' in src
    assert set(hv.HF_TO_SPDX.values()) <= hv.ALLOWED_LICENSES


def test_every_committed_snapshot_is_trimmed_to_what_vetting_reads() -> None:
    """Snapshots are committed, so they hold only the fields the rules use (no downloads,
    likes, spaces or author data that would churn on every refresh)."""
    allowed = {
        "id",
        "sha",
        "private",
        "gated",
        "library_name",
        "pipeline_tag",
        "config",
        "securityRepoStatus",
        "siblings",
        "cardData",
    }
    for path in SNAPSHOTS.rglob("*.json"):
        snap = json.loads(path.read_text())
        assert set(snap["api"]) <= allowed, path
        repo, _, sha = (
            path.relative_to(SNAPSHOTS).as_posix().removesuffix(".json").partition("@")
        )
        assert snap["request"] == {"repo": repo, "revision": sha}, path


@pytest.mark.parametrize("repo", ["a..b/c", "a/b--c"])
def test_double_dots_and_dashes_are_refused_even_when_the_pattern_matches(repo) -> None:
    """refuses them before any Hub call, not only when the canonical id differs."""
    assert hv.REPO_PATTERN.fullmatch(repo)
    with pytest.raises(hv.Refusal) as exc:
        hv.check_repo_id(repo, SHA)
    assert exc.value.code == "REPO_ID_INVALID"


def test_a_gated_refusal_tells_the_administrator_how_to_get_access(snap) -> None:
    (r,) = _vet(snap, has_import_token=False).refusals
    help_ = r.as_dict()["help"]
    assert (
        help_["modelUrl"] == "https://huggingface.co/black-forest-labs/FLUX.1-schnell"
    )
    assert help_["tokensUrl"] == "https://huggingface.co/settings/tokens"
    assert help_["gatedReposUrl"] == "https://huggingface.co/settings/gated-repos"
    text = " ".join(help_["steps"])
    assert "Hub import token" in text and "Agree and access repository" in text
    assert "Read access to contents of all public gated repos" in text
    # a refusal with nothing to do carries no help
    assert "help" not in hv.Refusal("X", "R9.1", "m").as_dict()


def test_access_denied_with_a_token_has_the_same_steps_without_setting_one() -> None:
    r = hv.gated_access_denied("owner/model.v1", 403)
    assert r.code == "GATED_ACCESS_DENIED" and "403" in r.message
    assert r.help["modelUrl"] == "https://huggingface.co/owner/model.v1"
    assert not any("Set the deployment" in s for s in r.help["steps"])


def _with_index(snap: dict, **extra) -> dict[str, bytes]:
    index = json.loads(snap["files"]["model_index.json"]["content"]) | extra
    return _contents(snap) | {"model_index.json": json.dumps(index).encode()}


def test_a_boolean_pipeline_setting_passes_and_anything_else_there_is_refused(
    snap,
) -> None:
    assert _vet(
        snap, contents=_with_index(snap, force_zeros_for_empty_prompt=True)
    ).passed
    bad = _with_index(snap, force_zeros_for_empty_prompt=["my_pkg", "Hook"])
    assert "REMOTE_CODE" in _codes(_vet(snap, contents=bad))
    unknown = _with_index(snap, some_flag=True)
    assert "REMOTE_CODE" in _codes(_vet(snap, contents=unknown))


def test_a_precision_copy_beside_its_canonical_file_is_not_staged(snap) -> None:
    canonical = _sibling(snap, "vae/diffusion_pytorch_model.safetensors")
    snap["api"]["siblings"].append(
        {**canonical, "rfilename": "vae/diffusion_pytorch_model.fp16.safetensors"}
    )
    v = _vet(snap)
    paths = {f.path for f in v.selected}
    assert "vae/diffusion_pytorch_model.safetensors" in paths
    assert "vae/diffusion_pytorch_model.fp16.safetensors" not in paths
    assert v.passed


def test_the_smallest_instance_that_fits_is_chosen(snap) -> None:
    v = _vet(snap)  # FLUX.1-schnell: 33.7 GB of weights
    assert (
        v.fit["instanceType"] == "ml.g6e.xlarge" and v.fit["limitBytes"] == 48 * 10**9
    )
    small = [
        s
        for s in snap["api"]["siblings"]
        if not s["rfilename"].startswith(("transformer/", "text_encoder_2/model-"))
    ]
    snap["api"]["siblings"] = small
    v = _vet(snap)
    assert (
        v.fit["instanceType"] == "ml.g6.2xlarge" and v.fit["limitBytes"] == 24 * 10**9
    )


def _drop_encoders(snap: dict, weight_gb: float) -> None:
    """Resize the transformer's one weight file so the repository holds ``weight_gb`` GB."""
    target = "transformer/diffusion_pytorch_model-00001-of-00003.safetensors"
    assert any(s["rfilename"] == target for s in snap["api"]["siblings"])
    for s in snap["api"]["siblings"]:
        if s["rfilename"].endswith(".safetensors"):
            s["size"] = int(weight_gb * 10**9) if s["rfilename"] == target else 0


@pytest.mark.parametrize(
    ("gb", "instance", "plan", "gpus"),
    [
        (10, "ml.g6.2xlarge", "gpu", 1),  # one 24 GB GPU
        (33.7, "ml.g6e.xlarge", "gpu", 1),  # FLUX.1-schnell: unchanged
        (57.7, "ml.p4d.24xlarge", "multi-gpu", 8),  # Qwen-Image: split across 8 x 40 GB
        (300, "ml.p4d.24xlarge", "offload", 8),  # past 320 GB of GPUs, within host memory
    ],
)
def test_the_diffusers_fit_plan(snap, gb, instance, plan, gpus) -> None:
    _drop_encoders(snap, gb)
    v = _vet(snap)
    assert v.fit["instanceType"] == instance and v.fit["plan"] == plan
    assert v.fit["gpuCount"] == gpus
    assert not [r for r in v.refusals if r.code == "DOES_NOT_FIT"]


def test_the_diffusers_fit_refuses_what_no_instance_holds(snap) -> None:
    _drop_encoders(snap, 1200)  # 1200 GB: past 640 GB of GPUs and 2048 GB / 1.9 of host memory
    v = _vet(snap)
    assert "DOES_NOT_FIT" in {r.code for r in v.refusals}
    assert "instanceType" not in v.fit


def test_the_multi_gpu_plan_prefers_the_listed_order_and_falls_back_on_size() -> None:
    prof = hv.DIFFUSERS_ASYNC
    # The listed primary (p4d) first; g5.12xlarge is the admin's fallback choice.
    assert [n for n, *_ in prof.multi_gpu_instances] == [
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
    ]
    assert prof.plan(57_699_249_390)[:2] == ("multi-gpu", "ml.p4d.24xlarge")
    assert prof.plan(10 * 10**9)[:2] == ("gpu", "ml.g6.2xlarge")


def test_offload_needs_host_memory_at_the_serving_ratio() -> None:
    prof = dataclasses.replace(
        hv.DIFFUSERS_ASYNC, multi_gpu_instances=(("ml.g5.12xlarge", 24 * 10**9, 4, 192 * 10**9),)
    )
    # 100 GB: past 96 GB of GPUs (with headroom); 100 x 1.9 = 190 GB fits 192 GB of host memory.
    assert prof.plan(100 * 10**9)[:2] == ("offload", "ml.g5.12xlarge")
    assert prof.plan(102 * 10**9) is None  # 193.8 GB does not


def test_qwen_may_carry_a_scan_review() -> None:
    assert "Qwen" in hv.SCAN_REVIEW_OWNERS


# ── tei-async ──────────────────────────────────────────────────

BGE = (
    SNAPSHOTS
    / "BAAI"
    / "bge-small-en-v1.5@5c38ec7c405ec4b44b94cc5a9bb96e735b38267a.json"
)
BGE_REPO, BGE_SHA = "BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"


def _vet_bge(contents: dict[str, bytes] | None = None) -> hv.Vetting:
    snap = json.loads(BGE.read_text())
    return hv.vet_hub_model(
        repo=BGE_REPO,
        revision=BGE_SHA,
        profile="tei-async",
        api=snap["api"],
        contents=contents if contents is not None else _contents(snap),
    )


def test_the_recorded_bge_small_snapshot_passes_on_a_cpu_instance() -> None:
    v = _vet_bge()
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert v.license == "MIT" and v.fit["instanceType"] == "ml.m5.xlarge"
    assert v.embedding_dim == 384 and v.as_dict()["embeddingDim"] == 384
    assert {f.path for f in v.selected} >= {"model.safetensors", "tokenizer.json"}


def test_an_architecture_tei_was_not_reviewed_for_is_refused() -> None:
    contents = _contents(json.loads(BGE.read_text()))
    config = json.loads(contents["config.json"])
    config["architectures"] = ["NomicBertModel"]
    contents["config.json"] = json.dumps(config).encode()
    v = _vet_bge(contents)
    assert "REMOTE_CODE" in _codes(v)
    assert any("NomicBertModel" in r.message for r in v.refusals)


def test_a_config_without_a_width_is_refused() -> None:
    contents = _contents(json.loads(BGE.read_text()))
    config = json.loads(contents["config.json"])
    del config["hidden_size"]
    contents["config.json"] = json.dumps(config).encode()
    assert "REMOTE_CODE" in _codes(_vet_bge(contents))


# ── onnx-asr-lambda ────────────────────────────────────────────

WHISPER = (
    SNAPSHOTS
    / "onnx-community"
    / "whisper-base@27a07b4b52b3a4c5886134bb4320e93e1a4bbc7c.json"
)


def test_the_recorded_whisper_onnx_export_passes_on_lambda() -> None:
    snap = json.loads(WHISPER.read_text())
    v = hv.vet_hub_model(
        repo="onnx-community/whisper-base",
        revision="27a07b4b52b3a4c5886134bb4320e93e1a4bbc7c",
        profile="onnx-asr-lambda",
        api=snap["api"],
        contents=_contents(snap),
    )
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert {f.path for f in v.selected} == set(hv.ONNX_ASR_LAMBDA.required)
    assert v.embedding_dim is None


def test_the_api_only_first_pass_does_not_refuse_an_unread_config() -> None:
    """hub_preflight vets the API response before reading files; that pass must not refuse."""
    snap = json.loads(BGE.read_text())
    v = hv.vet_hub_model(
        repo=BGE_REPO,
        revision=BGE_SHA,
        profile="tei-async",
        api=snap["api"],
        contents=None,
    )
    assert "config.json was not read" not in [r.message for r in v.refusals]


# ── onnx-vision-lambda ─────────────────────────────────────────

SWIN = (
    SNAPSHOTS
    / "onnx-community"
    / "swin-tiny-patch4-window7-224-ONNX@5e1ad787e956d6d5d106d800f308b1a7416cc052.json"
)
RTDETR = (
    SNAPSHOTS
    / "onnx-community"
    / "rtdetr_v2_r18vd-ONNX@936f90b6a476c6da4dfe053fc521af55285976ba.json"
)


def _vet_vision(path, contents=None, api_edit=None):
    snap = json.loads(path.read_text())
    if api_edit:
        api_edit(snap["api"])
    return hv.vet_hub_model(
        repo=snap["api"]["id"],
        revision=snap["api"]["sha"],
        profile="onnx-vision-lambda",
        api=snap["api"],
        contents=contents if contents is not None else _contents(snap),
    )


@pytest.mark.parametrize(
    ("path", "task", "labels"),
    [(SWIN, "image-classification", 1000), (RTDETR, "object-detection", 80)],
)
def test_the_recorded_vision_exports_pass(path, task, labels) -> None:
    v = _vet_vision(path)
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert v.vision == {"task": task, "numLabels": labels}
    assert v.as_dict()["vision"]["task"] == task


def test_a_vision_repository_with_another_task_is_refused() -> None:
    v = _vet_vision(
        SWIN, api_edit=lambda a: a.update(pipeline_tag="image-segmentation")
    )
    assert any(r.rule == "R10.2" for r in v.refusals)


# ── vllm-async ─────────────────────────────────────────────────

QWEN = (
    SNAPSHOTS
    / "Qwen"
    / "Qwen2.5-7B-Instruct@a09a35458c702b33eeacc393d103063234e8bc28.json"
)
QWEN_REPO, QWEN_SHA = (
    "Qwen/Qwen2.5-7B-Instruct",
    "a09a35458c702b33eeacc393d103063234e8bc28",
)


def _vet_qwen(
    contents: dict[str, bytes] | None = None, api: dict | None = None
) -> hv.Vetting:
    snap = json.loads(QWEN.read_text())
    return hv.vet_hub_model(
        repo=QWEN_REPO,
        revision=QWEN_SHA,
        profile="vllm-async",
        api=api or snap["api"],
        contents=_contents(snap) if contents is None else contents,
    )


def test_the_recorded_qwen_snapshot_passes_on_one_24_gb_gpu() -> None:
    v = _vet_qwen()
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert v.license == "Apache-2.0"
    assert v.fit["instanceType"] == "ml.g5.2xlarge"
    # GPU memory at least 1.2 x the weights.
    assert 1.2 * v.fit["weightBytes"] <= v.fit["limitBytes"]
    assert v.as_dict()["text"] == {"contextLength": 32768}
    assert {f.path for f in v.selected} >= {
        "model-00004-of-00004.safetensors",
        "model.safetensors.index.json",
        "tokenizer_config.json",
    }
    assert "LICENSE" not in {f.path for f in v.selected}


def test_a_model_without_a_chat_template_is_refused() -> None:
    contents = _contents(json.loads(QWEN.read_text()))
    tok = json.loads(contents["tokenizer_config.json"])
    tok.pop("chat_template")
    contents["tokenizer_config.json"] = json.dumps(tok).encode()
    v = _vet_qwen(contents)
    assert [r.code for r in v.refusals] == ["FILE_MISSING"]
    assert "chat_template" in v.refusals[0].message


def test_an_architecture_vllm_was_not_reviewed_for_is_refused() -> None:
    contents = _contents(json.loads(QWEN.read_text()))
    cfg = json.loads(contents["config.json"])
    cfg["architectures"] = ["DeepseekV3ForCausalLM"]
    contents["config.json"] = json.dumps(cfg).encode()
    assert "REMOTE_CODE" in _codes(_vet_qwen(contents))


def test_a_repository_that_is_not_text_generation_is_refused() -> None:
    api = json.loads(QWEN.read_text())["api"]
    api["pipeline_tag"] = "feature-extraction"
    assert "FILE_NOT_ALLOWED" in _codes(_vet_qwen(api=api))


def test_a_model_too_large_for_one_gpu_is_refused() -> None:
    api = json.loads(QWEN.read_text())["api"]
    for s in api["siblings"]:
        if s["rfilename"].endswith(".safetensors"):
            s["size"] *= 3
            s["lfs"]["size"] = s["size"]
    v = _vet_qwen(api=api)
    assert "DOES_NOT_FIT" in _codes(v)


def test_the_first_pass_vets_the_api_response_alone() -> None:
    assert _vet_qwen(contents={}).passed


# ── a reviewed import of a repository the Hub has not finished scanning ──

_SAM2_SNAP = (
    HERE.parents[1]
    / "extensions/models/hub-snapshots/facebook"
    / "sam2.1-hiera-large@665f8e2ad61cf5f53d65644ff27c8ee525124610.json"
)


def _sam2(**over):
    snap = json.loads(_SAM2_SNAP.read_text())
    api = {**snap["api"], **over.pop("api", {})}
    contents = {
        k: v["content"].encode() for k, v in snap["files"].items() if "content" in v
    }
    return hv.vet_hub_model(
        repo=over.pop("repo", "facebook/sam2.1-hiera-large"),
        revision="665f8e2ad61cf5f53d65644ff27c8ee525124610",
        profile="sam-async",
        api={**api, "id": over.get("id", api["id"])},
        contents=contents,
        has_import_token=True,
        **over,
    )


REVIEW = hv.ScanReview("Meta's checkpoint", "reviewer", "mr")


def test_an_unscanned_repository_is_refused_without_a_review() -> None:
    v = _sam2()
    assert [r.code for r in v.refusals] == ["SECURITY_SCAN"]


def test_a_reviewed_facebook_repository_staging_only_safe_files_passes() -> None:
    v = _sam2(scan_review=REVIEW)
    assert v.passed, [r.as_dict() for r in v.refusals]
    assert v.segmentation == {"family": "sam2"}
    assert {f.path for f in v.selected} == {
        "config.json",
        "model.safetensors",
        "preprocessor_config.json",
        "processor_config.json",
    }


def test_a_review_never_admits_a_flagged_staged_file() -> None:
    flagged = {"scansDone": False, "filesWithIssues": [{"path": "model.safetensors"}]}
    v = _sam2(scan_review=REVIEW, api={"securityRepoStatus": flagged})
    assert any("flagged" in r.message for r in v.refusals)


def test_a_flagged_file_that_is_not_staged_does_not_block_a_review() -> None:
    flagged = {
        "scansDone": False,
        "filesWithIssues": [{"path": "sam2.1_hiera_large.pt"}],
    }
    assert _sam2(scan_review=REVIEW, api={"securityRepoStatus": flagged}).passed


def test_a_review_is_only_for_listed_publishers(monkeypatch) -> None:
    monkeypatch.setattr(hv, "SCAN_REVIEW_OWNERS", frozenset({"someone-else"}))
    v = _sam2(scan_review=REVIEW)
    assert any("not a publisher" in r.message for r in v.refusals)


def test_scan_review_owners_match_the_catalog() -> None:
    sys.path.insert(0, str(HERE.parents[1] / "backend" / "src"))
    from models.runtime.hf_catalog import SCAN_REVIEW_OWNERS  # noqa: PLC0415

    assert hv.SCAN_REVIEW_OWNERS == SCAN_REVIEW_OWNERS


def test_flux2_dev_is_admitted_by_the_multi_gpu_rule() -> None:
    # ~64 GB transformer + ~48 GB Mistral3 text encoder + the VAE, in bf16.
    weights = 114 * 10**9
    prof = hv.DIFFUSERS_ASYNC
    assert prof.plan(weights)[:2] == ("multi-gpu", "ml.p4d.24xlarge")
    need = weights + prof.headroom(weights)
    fits = [n for n, per_gpu, count, _ in prof.multi_gpu_instances if need <= per_gpu * count]
    assert "ml.g6e.12xlarge" in fits  # 4 x 48 GB: the us-east-1 choice
    assert "Flux2Pipeline" in prof.diffusers_pipelines
    assert ("transformers", "Mistral3ForConditionalGeneration") in prof.diffusers_components
    assert ("transformers", "PixtralProcessor") in prof.diffusers_components


@pytest.mark.parametrize(
    ("spdx", "repo"),
    [
        ("LicenseRef-FLUX-Non-Commercial", "black-forest-labs/FLUX.2-dev"),
        ("LicenseRef-FLUX-Non-Commercial", "black-forest-labs/FLUX.2-klein-9B"),
        ("LicenseRef-FLUX-1-dev-Non-Commercial", "black-forest-labs/FLUX.1-dev"),
        ("LicenseRef-FLUX-1-dev-Non-Commercial", "InstantX/FLUX.1-dev-Controlnet-Union"),
        ("LicenseRef-LTX-2-Community", "Lightricks/LTX-2.5"),
        ("LicenseRef-LTX-2-Community", "Lightricks/LTX-2.5-Diffusers"),
        ("LicenseRef-FLUX-1-dev-Non-Commercial", "Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0"),
        ("LicenseRef-MiniMax-H3-Community", "lightx2v/Minimax-h3-Turbo"),
    ],
)
def test_a_scoped_licence_resolves_for_its_repository_only(spdx, repo) -> None:
    api = {"cardData": {"license": "other"}}
    override = hv.LicenseOverride("Name", spdx, "reviewed", "legal", "!3")
    assert hv.resolve_license(api, override, repo) == spdx
    with pytest.raises(hv.Refusal):
        hv.resolve_license(api, override, "someone/else")


def test_flux2_dev_selects_its_pixtral_processor_files_and_all_weights() -> None:
    names = [
        ("model_index.json", 431),
        ("flux2-dev.safetensors", 64_446_596_128),  # the root copy is never staged
        ("tokenizer/tokenizer.json", 17_078_037),
        ("tokenizer/preprocessor_config.json", 700),
        ("tokenizer/processor_config.json", 189),
        ("tokenizer/chat_template.jinja", 2670),
        ("text_encoder/model-00001-of-00010.safetensors", 4_883_550_696),
        ("transformer/diffusion_pytorch_model-00001-of-00007.safetensors", 9_935_797_200),
        ("vae/diffusion_pytorch_model.safetensors", 336_213_556),
        ("teaser_generation.png", 23_264_407),
    ]
    siblings = [{"rfilename": n, "size": z, "blobId": "a" * 40} for n, z in names]
    selected, refusals = hv.select_files(siblings, hv.DIFFUSERS_ASYNC)
    assert not [r for r in refusals if r.code == "FILE_NOT_ALLOWED"]
    files = {f.path for f in selected}
    assert "tokenizer/preprocessor_config.json" in files
    assert "tokenizer/processor_config.json" in files
    assert "flux2-dev.safetensors" not in files and "teaser_generation.png" not in files
