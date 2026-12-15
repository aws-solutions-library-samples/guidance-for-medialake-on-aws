"""``VET_ONLY`` and ``TOKEN_CHECK`` (task 5.2a), against a fake Hub built from the real snapshot."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
_spec = importlib.util.spec_from_file_location(
    "hub_preflight", HERE / "hub_preflight.py"
)
assert _spec is not None and _spec.loader is not None
hp = importlib.util.module_from_spec(_spec)
sys.modules["hub_preflight"] = hp
_spec.loader.exec_module(hp)
hv = hp.hv

REPO = "black-forest-labs/FLUX.1-schnell"
SHA = "741f7c3ce8b383c54771c7003378a50191e9efe9"
SNAP = json.loads(
    (
        HERE.parents[1]
        / "extensions"
        / "models"
        / "hub-snapshots"
        / "black-forest-labs"
        / f"FLUX.1-schnell@{SHA}.json"
    ).read_text()
)


def _blob(content: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(content) + content).hexdigest()


class FakeHub:
    """Serves the snapshot's API response and synthetic non-LFS file bodies.

    The real file bodies are not all committed, so every non-LFS sibling is rewritten to a
    small body with a matching size and blob SHA-1: what is under test is the reading and
    hashing, not FLUX's bytes.
    """

    def __init__(self, *, gated_denied: bool = False) -> None:
        self.api = json.loads(json.dumps(SNAP["api"]))
        self.bodies: dict[str, bytes] = {}
        for s in self.api["siblings"]:
            if s.get("lfs"):
                continue
            recorded = SNAP["files"].get(s["rfilename"], {})
            if "content" in recorded:
                body = recorded["content"].encode()
            elif s["rfilename"].endswith(".json"):
                body = json.dumps({"stand_in_for": s["rfilename"]}).encode()
            else:
                body = f"{s['rfilename']}\n".encode()
            s["size"], s["blobId"] = len(body), _blob(body)
            self.bodies[s["rfilename"]] = body
        self.urls: list[str] = []
        self.gated_denied = gated_denied

    def open(self, url: str):
        self.urls.append(url)
        if url.endswith("/api/whoami-v2"):
            raise AssertionError("not a token check")
        if "/api/models/" in url:
            return io.BytesIO(json.dumps(self.api).encode())
        if self.gated_denied:
            raise hp.PreflightFailure("GATED_ACCESS_DENIED", "denied")
        path = url.split(f"/resolve/{SHA}/", 1)[1]
        return io.BytesIO(self.bodies[path])


def _vet(hub: FakeHub, token="t", **kw):
    return hp.vet_only(
        repo=REPO,
        revision=SHA,
        profile="diffusers-async",
        token=token,
        open_url=hub.open,
        **kw,
    )


def test_vet_only_passes_and_hashes_every_selected_file() -> None:
    hub = FakeHub()
    r = _vet(hub)
    assert r["passed"] and r["status"] == "succeeded" and r["tokenUsed"]
    assert len(r["files"]) == 23 and all("sha256" in f for f in r["files"])
    for f in r["files"]:
        if not f["lfs"]:
            assert f["sha256"] == hashlib.sha256(hub.bodies[f["file"]]).hexdigest()
    # only the API and the non-LFS files were fetched: no weight was downloaded
    assert not any(u.endswith(".safetensors") for u in hub.urls)


def test_a_gated_repo_without_a_token_is_refused_without_fetching_files() -> None:
    hub = FakeHub()
    r = _vet(hub, token=None)
    assert not r["passed"] and [x["code"] for x in r["refusals"]] == ["GATED_NO_TOKEN"]
    assert r["refusals"][0]["help"]["modelUrl"].endswith("/FLUX.1-schnell")
    assert len(hub.urls) == 1 and not r["tokenUsed"]


def test_a_token_the_hub_refuses_fails_with_the_access_steps() -> None:
    with pytest.raises(hp.PreflightFailure) as exc:
        _vet(FakeHub(gated_denied=True))
    assert exc.value.code == "GATED_ACCESS_DENIED"


def test_a_tampered_config_is_a_hash_refusal_not_a_pass() -> None:
    hub = FakeHub()
    hub.bodies["vae/config.json"] = b'{"x": 1}' + b" " * (
        len(hub.bodies["vae/config.json"]) - 8
    )
    r = _vet(hub)
    assert not r["passed"] and any(x["code"] == "HASH_MISMATCH" for x in r["refusals"])


def test_an_auto_map_in_a_downloaded_config_is_refused() -> None:
    hub = FakeHub()
    body = json.dumps({"auto_map": {"AutoModel": "m.X"}}).encode()
    hub.bodies["transformer/config.json"] = body
    for s in hub.api["siblings"]:
        if s["rfilename"] == "transformer/config.json":
            s["size"], s["blobId"] = len(body), _blob(body)
    r = _vet(hub)
    assert any(x["code"] == "REMOTE_CODE" for x in r["refusals"])


def test_an_oversized_non_lfs_file_is_refused_unread(monkeypatch) -> None:
    monkeypatch.setattr(hp, "MAX_SMALL_FILE", 100)
    hub = FakeHub()
    r = _vet(hub)
    assert any(
        x["code"] == "FILE_NOT_ALLOWED" and "too large" in x["message"]
        for x in r["refusals"]
    )


def test_a_repository_the_hub_does_not_serve_is_refused() -> None:
    def gone(url):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO())

    r = hp.vet_only(
        repo=REPO, revision=SHA, profile="diffusers-async", token=None, open_url=gone
    )
    assert not r["passed"] and r["refusals"][0]["code"] == "REPO_ID_INVALID"


def test_an_invalid_repo_id_never_reaches_a_url() -> None:
    def never(url):
        raise AssertionError(url)

    with pytest.raises(hv.Refusal):
        hp.vet_only(
            repo="a/../b",
            revision=SHA,
            profile="diffusers-async",
            token=None,
            open_url=never,
        )


# ── TOKEN_CHECK ───────────────────────────────────────────────────────────


def _whoami(role="fineGrained", gated=True, global_=(), scoped=()):
    return {
        "name": "importer",
        "auth": {
            "type": "access_token",
            "accessToken": {
                "role": role,
                "fineGrained": {
                    "canReadGatedRepos": gated,
                    "global": list(global_),
                    "scoped": [
                        {
                            "entity": {"type": "user", "name": "importer"},
                            "permissions": list(scoped),
                        }
                    ],
                },
            },
        },
    }


def test_a_read_only_fine_grained_gated_token_is_valid() -> None:
    valid, reason, facts = hp.check_import_token(
        _whoami(scoped=["repo.content.read", "repo.access.read"])
    )
    assert valid and reason is None
    assert facts == {
        "account": "importer",
        "fineGrained": True,
        "canReadGatedRepos": True,
        "forbiddenPermissions": [],
    }


@pytest.mark.parametrize(
    ("whoami", "expected"),
    [
        (_whoami(role="write"), "fine-grained"),
        (_whoami(role="read"), "fine-grained"),
        (_whoami(gated=False), "gated repositories"),
        (_whoami(scoped=["repo.write"]), "repo.write"),
        (_whoami(scoped=["inference.serverless.write"]), "inference"),
        (_whoami(global_=["org.admin"]), "org.admin"),
        (_whoami(global_=["discussion.write"]), "discussion.write"),
    ],
)
def test_tokens_that_can_do_more_than_read_are_invalid(whoami, expected) -> None:
    valid, reason, _ = hp.check_import_token(whoami)
    assert not valid and expected in reason


def test_token_check_without_a_token_or_with_a_refused_one() -> None:
    assert hp.token_check(None)["valid"] is False

    def refused(url):
        raise hp.PreflightFailure("GATED_ACCESS_DENIED", "401")

    r = hp.token_check("t", open_url=refused)
    assert r["valid"] is False and "refused the token" in r["reason"]


def test_token_check_reads_whoami_only() -> None:
    seen = []

    def hub(url):
        seen.append(url)
        return io.BytesIO(json.dumps(_whoami(scoped=["repo.content.read"])).encode())

    assert hp.token_check("t", open_url=hub)["valid"] is True
    assert seen == ["https://huggingface.co/api/whoami-v2"]


def test_a_token_shaped_value_is_never_written() -> None:
    class S3:
        def put_object(self, **kw):
            raise AssertionError("written")

    with pytest.raises(hp.PreflightFailure) as exc:
        hp.write_result(S3(), "b", "r1", {"reason": "hf_" + "A" * 30})
    assert exc.value.code == "TOKEN_IN_RESULT"


def test_a_tei_preflight_reads_the_config_and_passes() -> None:
    """Both passes on the recorded bge-small snapshot: the API-only first pass must not refuse
    the config it has not read yet, and the second reads it and finds the width."""
    sha = "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"
    snap = json.loads(
        (
            HERE.parents[1]
            / "extensions/models/hub-snapshots/BAAI"
            / f"bge-small-en-v1.5@{sha}.json"
        ).read_text()
    )
    api = json.loads(json.dumps(snap["api"]))
    bodies: dict[str, bytes] = {}
    for s in api["siblings"]:
        if s.get("lfs"):
            continue
        recorded = snap["files"].get(s["rfilename"], {})
        if "content" in recorded:
            body = recorded["content"].encode()
        elif s["rfilename"].endswith(".json"):
            body = json.dumps({"stand_in_for": s["rfilename"]}).encode()
        else:
            body = f"{s['rfilename']}\n".encode()
        s["size"], s["blobId"] = len(body), _blob(body)
        bodies[s["rfilename"]] = body

    def open_url(url: str):
        if "/api/models/" in url:
            return io.BytesIO(json.dumps(api).encode())
        return io.BytesIO(bodies[url.split(f"/resolve/{sha}/", 1)[1]])

    r = hp.vet_only(
        repo="BAAI/bge-small-en-v1.5",
        revision=sha,
        profile="tei-async",
        token="",
        open_url=open_url,
    )
    assert r["passed"], r["refusals"]
    assert r["embeddingDim"] == 384


# ── companions ──────────────────────────────────────────────────────────────

CN_REPO = "InstantX/FLUX.1-dev-Controlnet-Union"
CN_SHA = "4f32d6f2b220f8873d49bb8acc073e1df180c994"
CN_CONFIG = json.dumps({"_class_name": "FluxControlNetModel", "num_mode": 10}).encode()
CN_OVERRIDE = hv.LicenseOverride(
    "flux-1-dev-non-commercial-license",
    "LicenseRef-FLUX-1-dev-Non-Commercial",
    "d",
    "r",
    "m",
)


class TwoRepoHub(FakeHub):
    """The FLUX.1-schnell snapshot plus a ControlNet repository."""

    def __init__(self, *, cn_class: str = "FluxControlNetModel") -> None:
        super().__init__()
        self.cn_config = json.dumps({"_class_name": cn_class, "num_mode": 10}).encode()
        self.cn_api = {
            "id": CN_REPO,
            "sha": CN_SHA,
            "private": False,
            "gated": False,
            "library_name": "diffusers",
            "cardData": {"license": "other"},
            "securityRepoStatus": {"scansDone": True, "filesWithIssues": []},
            "siblings": [
                {"rfilename": "config.json", "size": len(self.cn_config), "blobId": _blob(self.cn_config)},
                {
                    "rfilename": "diffusion_pytorch_model.safetensors",
                    "size": 6_603_953_920,
                    "blobId": "e" * 40,
                    "lfs": {"sha256": "f" * 64, "size": 6_603_953_920},
                },
            ],
        }

    def open(self, url: str):
        if f"/{CN_REPO}/" in url or url.endswith(f"/api/models/InstantX/FLUX.1-dev-Controlnet-Union/revision/{CN_SHA}?blobs=true&securityStatus=true"):
            self.urls.append(url)
            if "/api/models/" in url:
                return io.BytesIO(json.dumps(self.cn_api).encode())
            return io.BytesIO(self.cn_config)
        return super().open(url)


def _companion() -> "hp.CompanionSpec":
    return hp.CompanionSpec(CN_REPO, CN_SHA, "controlnet", license_override=CN_OVERRIDE)


def test_vet_only_vets_a_companion_and_adds_its_weights_to_the_fit() -> None:
    hub = TwoRepoHub()
    plain = _vet(TwoRepoHub())
    r = _vet(hub, companions=[_companion()])
    assert r["passed"], r["refusals"]
    (c,) = r["companions"]
    assert (c["repo"], c["revision"], c["mount"]) == (CN_REPO, CN_SHA, "controlnet")
    assert c["license"] == "LicenseRef-FLUX-1-dev-Non-Commercial"
    assert sorted(f["file"] for f in c["files"]) == [
        "config.json",
        "diffusion_pytorch_model.safetensors",
    ]
    assert all("sha256" in f for f in c["files"])
    assert c["weightBytes"] == 6_603_953_920
    assert r["weightBytes"] == plain["weightBytes"] + 6_603_953_920
    assert "companions" not in plain
    assert [f["file"] for f in r["files"]] == [f["file"] for f in plain["files"]]


def test_a_refused_companion_refuses_the_whole_entry() -> None:
    r = _vet(TwoRepoHub(cn_class="UNet2DConditionModel"), companions=[_companion()])
    assert not r["passed"]
    assert any(
        x["code"] == "REMOTE_CODE" and x["message"].startswith(f"{CN_REPO}: ")
        for x in r["refusals"]
    )


def test_the_decisions_json_carries_companions_to_the_build() -> None:
    spec = hp._companion_spec(
        {
            "repo": CN_REPO,
            "revision": CN_SHA,
            "mount": "controlnet",
            "spdx": "LicenseRef-FLUX-1-dev-Non-Commercial",
            "license_override": {
                "license_name": "n",
                "decision": "d",
                "reviewer": "r",
                "mr": "m",
            },
            "scan_review": {"decision": "d", "reviewer": "r", "mr": "m"},
        }
    )
    assert spec.license_override.spdx == "LicenseRef-FLUX-1-dev-Non-Commercial"
    assert spec.scan_review.reviewer == "r" and spec.mount == "controlnet"


def test_a_variant_profile_vets_the_dit_the_entry_names() -> None:
    """``seedvr-async`` has three DiT files in one repository; ``only_files`` picks one."""
    sha = "a31b4bb015e3c4c5e0f518cfbe071c808e3929ce"
    snap = json.loads(
        (
            HERE.parents[1]
            / "extensions/models/hub-snapshots/Comfy-Org"
            / f"SeedVR2@{sha}.json"
        ).read_text()
    )

    def open_url(url: str):
        assert "/api/models/" in url, "no file is fetched: every selected file is LFS"
        return io.BytesIO(json.dumps(snap["api"]).encode())

    dit = "diffusion_models/seedvr2_7b_fp16.safetensors"
    kw = dict(repo="Comfy-Org/SeedVR2", revision=sha, profile="seedvr-async", token=None, open_url=open_url)
    r = hp.vet_only(**kw, only_files=[dit, "vae/ema_vae_fp16.safetensors"])
    assert r["passed"] and sorted(f["file"] for f in r["files"]) == [dit, "vae/ema_vae_fp16.safetensors"]
    refused = hp.vet_only(**kw)
    assert not refused["passed"] and refused["refusals"][0]["code"] == "FILE_NOT_ALLOWED"
