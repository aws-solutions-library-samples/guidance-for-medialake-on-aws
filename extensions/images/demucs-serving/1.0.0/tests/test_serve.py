"""Tests for the Demucs separation server.

WHAT THESE EXIST TO CATCH

Three defects shipped in this image at once, and all three were invisible until an
invocation ran on a GPU endpoint — a 40-minute rebuild per discovery:

  1. `sphn` was missing from a hand-written `--no-deps` dependency list, so the image
     built green and every invocation died at `import demucs.api`.
  2. `--wav` was passed to `demucs.separate`, which has no such flag in 4.1.0 (the format
     group is only `--flac`/`--mp3`; WAV is the default), so argparse exited 2.
  3. Nothing passed `--repo`, and `TORCH_HOME` does not redirect demucs' model
     resolution — `get_model(name, repo=None)` tries the HuggingFace hub first and then
     the public fbaipublicfiles URL. The container would have downloaded its own weights
     and never opened the staged, digest-reviewed checkpoint.

(2) and (3) are the ones checked here, because they are decisions encoded in this file
and they are exactly the kind of thing that gets "cleaned up" back into a break. (1) is
covered by the build-time import check in install-demucs.sh, which is the only place it
CAN be covered — a dependency's absence is a property of the image, not of this module.

The other thing covered is the shape of `result.json`, because `separation-collect`
flattens it into one copy/register instruction per region×stem and skips a stem whose
`uri` is missing rather than raising. A dropped key there loses a stem silently, which is
the failure mode this whole feature is least able to notice.

NOT covered, and only observable in the built image: that CUDA is present, that
separation produces musically correct stems, and that demucs' own filename-checksum
re-verification passes. The first is asserted by `--device cuda` failing loudly; the
third is asserted by demucs itself at load.

"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import sys
from typing import Any

import pytest

# boto3 builds a client at import, which needs a region even though no call is made.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "src" / "serve.py"
_spec = importlib.util.spec_from_file_location("demucs_serve", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules["demucs_serve"] = mod
_spec.loader.exec_module(mod)

#: The real pinned checkpoint's upstream basename and digest, from the registry entry.
UPSTREAM = "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th"
UPSTREAM_BASENAME = "955717e8-8726e21a.th"


def _stage(tmp_path: pathlib.Path, body: bytes = b"checkpoint-bytes") -> pathlib.Path:
    """Build a fake SM_MODEL_DIR mount the way AudioModelArtifactBuild leaves it."""
    model_dir = tmp_path / "model"
    model_dir.mkdir()
    (model_dir / "htdemucs.th").write_bytes(body)
    (model_dir / "provenance.json").write_text(
        json.dumps(
            {
                "model_id": "demucs-htdemucs",
                "version": "4.1.0",
                "artifacts": [
                    {
                        "filename": "htdemucs.th",
                        "upstream": UPSTREAM,
                        "member": "",
                        "sha256": hashlib.sha256(body).hexdigest(),
                        "size_bytes": str(len(body)),
                    }
                ],
            }
        )
    )
    return model_dir


@pytest.fixture
def staged(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """A verified model mount plus a stub for demucs' bundled `remote/` directory."""
    model_dir = _stage(tmp_path)
    monkeypatch.setattr(mod, "MODEL_DIR", model_dir)
    monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

    # demucs is not installed where these run, so the bag definition it would copy from
    # the installed package is stubbed. Its CONTENT is upstream's: `models: ['955717e8']`.
    remote = tmp_path / "remote"
    remote.mkdir()
    (remote / "htdemucs.yaml").write_text("models: ['955717e8']\n")
    monkeypatch.setattr(mod, "_demucs_remote_root", lambda: remote)
    return model_dir


class TestModelRepoAssembly:
    """The staged checkpoint has to be reachable through demucs' LocalRepo conventions."""

    def test_the_checkpoint_is_exposed_under_its_upstream_basename(
        self, staged: pathlib.Path
    ) -> None:
        # LocalRepo.scan parses `<sig>-<checksum>.th`. Staged as `htdemucs.th`, it would
        # register under the signature "htdemucs" and carry no checksum for demucs to
        # re-verify; under the upstream name it registers as `955717e8`, which is what
        # htdemucs.yaml actually asks for.
        repo = mod._build_model_repo()

        linked = repo / UPSTREAM_BASENAME
        assert linked.is_symlink(), f"expected a symlink named {UPSTREAM_BASENAME} in {repo}"
        assert linked.resolve() == (staged / "htdemucs.th").resolve()

    @pytest.mark.usefixtures("staged")
    def test_the_bag_definition_is_present_so_the_name_htdemucs_resolves(self) -> None:
        # BagOnlyRepo scans the REPO directory for `<name>.yaml` — not the installed
        # package's own remote/ dir. Without this copy, `-n htdemucs` raises
        # "htdemucs is neither a single pre-trained model or a bag of models".
        repo = mod._build_model_repo()
        assert (repo / "htdemucs.yaml").is_file()
        assert "955717e8" in (repo / "htdemucs.yaml").read_text()

    @pytest.mark.usefixtures("staged")
    def test_it_is_a_symlink_rather_than_a_copy(self) -> None:
        # An 80 MB copy per container start, on a mount that is already local, buys
        # nothing and slows every cold start on the slowest instance in the fleet.
        repo = mod._build_model_repo()
        assert (repo / UPSTREAM_BASENAME).is_symlink()

    @pytest.mark.usefixtures("staged")
    def test_rerunning_is_idempotent(self) -> None:
        mod._build_model_repo()
        mod._build_model_repo()  # must not raise FileExistsError on the symlink
        assert (mod.MODEL_REPO_DIR / UPSTREAM_BASENAME).is_symlink()


class TestCheckpointVerification:
    """A wrong checkpoint must stop the container, not produce wrong stems."""

    def test_a_digest_mismatch_is_refused(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model_dir = _stage(tmp_path)
        # Same length, different bytes: the size check alone would not notice.
        (model_dir / "htdemucs.th").write_bytes(b"tampered-bytes!!")
        monkeypatch.setattr(mod, "MODEL_DIR", model_dir)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

        with pytest.raises(mod.SeparationError, match="pinned digest"):
            mod._build_model_repo()

    def test_a_missing_mount_is_refused(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        monkeypatch.setattr(mod, "MODEL_DIR", empty)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

        with pytest.raises(mod.SeparationError, match="provenance.json"):
            mod._build_model_repo()

    def test_a_missing_artifact_file_is_refused(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        model_dir = _stage(tmp_path)
        (model_dir / "htdemucs.th").unlink()
        monkeypatch.setattr(mod, "MODEL_DIR", model_dir)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

        with pytest.raises(mod.SeparationError, match="missing from the mount"):
            mod._build_model_repo()

    def test_an_upstream_that_is_not_a_checkpoint_is_refused(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The repo filename is DERIVED from the upstream URL so a re-pin needs no code
        # change. That derivation has to fail loudly rather than produce a name demucs
        # will silently ignore.
        model_dir = _stage(tmp_path)
        provenance = json.loads((model_dir / "provenance.json").read_text())
        provenance["artifacts"][0]["upstream"] = "https://example.invalid/weights.tar.gz"
        (model_dir / "provenance.json").write_text(json.dumps(provenance))
        monkeypatch.setattr(mod, "MODEL_DIR", model_dir)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

        with pytest.raises(mod.SeparationError, match="does not name a .th checkpoint"):
            mod._build_model_repo()


_REPO_ROOT = pathlib.Path(__file__).resolve().parents[5]


def _load_stage_bundle():
    spec = importlib.util.spec_from_file_location(
        "stage_bundle_for_demucs", _REPO_ROOT / "scripts" / "model_runtime" / "stage_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: its dataclasses resolve their module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _newest_model_package() -> pathlib.Path:
    """The demucs-htdemucs release that is served by THIS image version."""
    root = _REPO_ROOT / "extensions" / "models" / "demucs-htdemucs"
    image = f"extensions/images/demucs-serving/{_MODULE_PATH.parents[1].name}"
    for version in sorted(
        (p for p in root.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda p: tuple(int(x) for x in p.name.split(".")),
        reverse=True,
    ):
        if image in (version / "manifest.yaml").read_text():
            return version / "manifest.yaml"
    raise AssertionError(f"no demucs-htdemucs release is served by {image}")


class TestRuntimeStagedMount:
    """The contract with the runtime model staging (scripts/model_runtime/stage_bundle.py).

    The image used to require the CDK-era ``provenance.json``; the runtime staging writes
    the weights beside ``_bundle.json`` and nothing else, so every runtime installation of
    demucs-htdemucs failed at container start and ended PROVISION_FAILED.
    """

    @pytest.fixture
    def runtime_staged(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> str:
        stage = _load_stage_bundle()
        pins = stage.weight_pins(stage.load_manifest(_newest_model_package()))
        model_dir = tmp_path / "model"
        model_dir.mkdir()
        entries = []
        for pin in pins:
            body = f"weights for {pin.path}".encode()
            (model_dir / pin.path).write_bytes(body)
            entries.append((pin.path, hashlib.sha256(body).hexdigest(), len(body)))
        (model_dir / stage.BUNDLE_MANIFEST_FILE).write_bytes(
            stage.canonical_bundle_manifest(entries)
        )
        monkeypatch.setattr(mod, "MODEL_DIR", model_dir)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")
        remote = tmp_path / "remote"
        remote.mkdir()
        (remote / "htdemucs.yaml").write_text("models: ['955717e8']\n")
        monkeypatch.setattr(mod, "_demucs_remote_root", lambda: remote)
        return stage.bundle_digest(entries)

    def test_a_runtime_staged_mount_passes_the_whole_startup_check(
        self, runtime_staged: str
    ) -> None:
        import model_bundle

        verified = model_bundle.verify_from_env(
            mod.MODEL_DIR, {model_bundle.BUNDLE_DIGEST_ENV: runtime_staged}
        )
        assert verified == ["htdemucs.th"]
        repo = mod._build_model_repo()
        sha = hashlib.sha256((mod.MODEL_DIR / "htdemucs.th").read_bytes()).hexdigest()
        linked = repo / f"955717e8-{sha[:8]}.th"
        assert linked.is_symlink() and linked.resolve() == (mod.MODEL_DIR / "htdemucs.th")
        assert (repo / "htdemucs.yaml").is_file()

    def test_the_real_checkpoint_gets_its_upstream_basename(self) -> None:
        # Demucs re-checks the checksum part of the name against the file on load, so the
        # name derived from the pinned digest must be exactly the upstream basename.
        stage = _load_stage_bundle()
        (pin,) = stage.weight_pins(stage.load_manifest(_newest_model_package()))
        assert f"955717e8-{pin.sha256[:8]}.th" == UPSTREAM_BASENAME

    @pytest.mark.usefixtures("runtime_staged")
    def test_a_tampered_runtime_checkpoint_is_refused(self) -> None:
        (mod.MODEL_DIR / "htdemucs.th").write_bytes(b"tampered")
        with pytest.raises(mod.SeparationError, match="pinned digest"):
            mod._build_model_repo()

    def test_a_bag_with_several_signatures_is_refused(
        self, runtime_staged: str, tmp_path: pathlib.Path
    ) -> None:
        (tmp_path / "remote" / "htdemucs.yaml").write_text("models: ['a1', 'b2']\n")
        with pytest.raises(mod.SeparationError, match="exactly one of each"):
            mod._build_model_repo()


class TestSeparateCommandLine:
    """The argv handed to `demucs.separate` is a contract with demucs 4.1.0's parser."""

    @pytest.fixture
    def argv(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        captured: list[list[str]] = []

        def fake_run(args: list[str]) -> None:
            captured.append(args)
            # Produce the layout demucs really writes: <out>/<model>/<track>/<stem>.wav
            out = pathlib.Path(args[args.index("--out") + 1])
            stems = out / "htdemucs" / "region"
            stems.mkdir(parents=True, exist_ok=True)
            for name in mod.EXPECTED_STEMS:
                (stems / f"{name}.wav").write_bytes(b"RIFF")

        monkeypatch.setattr(mod, "_run", fake_run)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")
        source = tmp_path / "region.wav"
        source.write_bytes(b"RIFF")
        mod._separate(source, tmp_path / "out")
        return captured[0]

    def test_it_does_not_pass_the_nonexistent_wav_flag(self, argv: list[str]) -> None:
        # demucs 4.1.0's format group is --flac/--mp3 only and WAV is the default, so
        # `--wav` is an argparse error, not a no-op. This exited 2 on every invocation.
        assert "--wav" not in argv

    def test_it_resolves_the_model_from_the_local_repo(self, argv: list[str]) -> None:
        # Without --repo, demucs reaches for HuggingFace and then the public internet,
        # and the pinned staged checkpoint is never opened.
        assert "--repo" in argv
        assert argv[argv.index("--repo") + 1] == str(mod.MODEL_REPO_DIR)

    def test_it_names_the_device_rather_than_letting_demucs_choose(self, argv: list[str]) -> None:
        # demucs silently falls back to CPU when CUDA is unavailable. On a GPU endpoint
        # that is a 20x slowdown that still reports success.
        assert "--device" in argv
        assert argv[argv.index("--device") + 1] == mod.DEVICE

    def test_it_requests_the_expected_model(self, argv: list[str]) -> None:
        assert argv[argv.index("-n") + 1] == mod.DEMUCS_MODEL_NAME

    def test_it_finds_stems_in_the_layout_demucs_actually_writes(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # <out>/<model>/<track>/<stem>.wav — asserted here because the wrapper globs for
        # it, and a layout change would otherwise surface as "no vocals.wav" on GPU.
        def fake_run(args: list[str]) -> None:
            out = pathlib.Path(args[args.index("--out") + 1])
            stems = out / "htdemucs" / "region"
            stems.mkdir(parents=True, exist_ok=True)
            (stems / "vocals.wav").write_bytes(b"RIFF")

        monkeypatch.setattr(mod, "_run", fake_run)
        source = tmp_path / "region.wav"
        source.write_bytes(b"RIFF")

        stem_dir = mod._separate(source, tmp_path / "out")
        assert (stem_dir / "vocals.wav").is_file()

    def test_no_stems_is_an_error_rather_than_an_empty_result(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mod, "_run", lambda _args: None)
        source = tmp_path / "region.wav"
        source.write_bytes(b"RIFF")

        with pytest.raises(mod.SeparationError, match="no vocals.wav"):
            mod._separate(source, tmp_path / "out")


class _FakeS3:
    """Just enough S3 to observe what the wrapper writes."""

    def __init__(self, master: pathlib.Path) -> None:
        self._master = master
        self.uploaded: list[str] = []
        self.objects: dict[str, bytes] = {}

    # boto3's signatures are mirrored exactly, so the arguments this fake ignores are
    # part of the interface being stood in for rather than dead parameters.
    def download_file(self, _bucket: str, _key: str, dest: str) -> None:
        pathlib.Path(dest).write_bytes(self._master.read_bytes())

    def upload_file(self, _local: str, _bucket: str, key: str) -> None:
        self.uploaded.append(key)

    def put_object(self, **kwargs: Any) -> None:
        self.objects[kwargs["Key"]] = kwargs["Body"]


class TestResultContract:
    """`separation-collect` reads these exact fields; a missing one loses a stem."""

    @pytest.fixture
    def result(self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        master = tmp_path / "master.wav"
        master.write_bytes(b"RIFF" + b"\0" * 64)
        fake = _FakeS3(master)
        monkeypatch.setattr(mod, "s3", fake)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

        def fake_run(args: list[str]) -> None:
            if args[0] == "ffmpeg":
                pathlib.Path(args[-1]).write_bytes(b"RIFF" + b"\0" * 32)
                return
            out = pathlib.Path(args[args.index("--out") + 1])
            stems = out / "htdemucs" / "track"
            stems.mkdir(parents=True, exist_ok=True)
            for name in mod.EXPECTED_STEMS:
                (stems / f"{name}.wav").write_bytes(b"RIFF" + name.encode())

        monkeypatch.setattr(mod, "_run", fake_run)

        ack = mod.handle_invocation(
            json.dumps(
                {
                    "jobId": "job-1",
                    "input": {
                        "audioUri": "s3://pipeline/master.wav",
                        "regions": [
                            {"startMs": 0, "endMs": 30000},
                            {"startMs": 60000, "endMs": 90000},
                        ],
                    },
                    "output": {"resultPrefix": "s3://pipeline/out/job-1"},
                }
            ).encode()
        )
        manifest = json.loads(fake.objects["out/job-1/result.json"])
        manifest["_ack"] = ack
        manifest["_uploaded"] = fake.uploaded
        return manifest

    def test_every_region_carries_every_stem_with_the_fields_collect_reads(
        self, result: dict[str, Any]
    ) -> None:
        assert len(result["regions"]) == 2
        for region in result["regions"]:
            assert set(region["stems"]) == set(mod.EXPECTED_STEMS)
            for stem in region["stems"].values():
                assert stem["uri"].startswith("s3://")
                assert stem["sizeBytes"] > 0
                assert len(stem["sha256"]) == 64

    def test_region_bounds_survive_so_cues_can_be_rebased_to_asset_time(
        self, result: dict[str, Any]
    ) -> None:
        # A stem's timeline is region-relative. Without startMs travelling beside it,
        # every cue in a multi-song asset lands at the wrong timestamp.
        assert [(r["startMs"], r["endMs"]) for r in result["regions"]] == [
            (0, 30000),
            (60000, 90000),
        ]

    def test_stems_are_keyed_per_region_so_they_cannot_overwrite_each_other(
        self, result: dict[str, Any]
    ) -> None:
        keys = result["_uploaded"]
        assert len(keys) == len(set(keys)) == 2 * len(mod.EXPECTED_STEMS)
        assert all("region-000" in k or "region-001" in k for k in keys)

    def test_the_manifest_declares_its_schema_and_sample_rate(self, result: dict[str, Any]) -> None:
        assert result["schema"] == mod.RESULT_SCHEMA
        assert result["sampleRate"] == mod.SAMPLE_RATE
        assert result["provenance"]["modelId"] == mod.MODEL_ID

    def test_an_empty_region_list_means_the_whole_file(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        master = tmp_path / "master.wav"
        master.write_bytes(b"RIFF" + b"\0" * 64)
        fake = _FakeS3(master)
        monkeypatch.setattr(mod, "s3", fake)
        monkeypatch.setattr(mod, "MODEL_REPO_DIR", tmp_path / "repo")

        def fake_run(args: list[str]) -> None:
            out = pathlib.Path(args[args.index("--out") + 1])
            stems = out / "htdemucs" / "master"
            stems.mkdir(parents=True, exist_ok=True)
            for name in mod.EXPECTED_STEMS:
                (stems / f"{name}.wav").write_bytes(b"RIFF")

        monkeypatch.setattr(mod, "_run", fake_run)

        mod.handle_invocation(
            json.dumps(
                {
                    "jobId": "job-2",
                    "input": {"audioUri": "s3://pipeline/master.wav"},
                    "output": {"resultPrefix": "s3://pipeline/out/job-2"},
                }
            ).encode()
        )
        manifest = json.loads(fake.objects["out/job-2/result.json"])
        assert len(manifest["regions"]) == 1
        assert manifest["regions"][0] == {
            "startMs": 0,
            "endMs": 0,
            "stems": manifest["regions"][0]["stems"],
        }


class TestContractFaults:
    """A caller mistake must be a 4xx-shaped fault, not a retried model failure."""

    @pytest.mark.parametrize(
        ("body", "match"),
        [
            (b"not json", "not JSON"),
            (b"[]", "must be a JSON object"),
            (json.dumps({"output": {"resultPrefix": "s3://b/p"}}).encode(), "audioUri"),
            (json.dumps({"input": {"audioUri": "s3://b/k"}}).encode(), "resultPrefix"),
            (
                json.dumps(
                    {
                        "input": {"audioUri": "s3://b/k", "regions": {}},
                        "output": {"resultPrefix": "s3://b/p"},
                    }
                ).encode(),
                "must be a list",
            ),
        ],
    )
    def test_malformed_requests_raise_contract_errors(self, body: bytes, match: str) -> None:
        with pytest.raises(mod.ContractError, match=match):
            mod.handle_invocation(body)


class TestRegionsAreValidatedBeforeAnyS3Call:
    """A bad region is a contract fault raised before the master is downloaded.

    The image used to read each region's bounds inside the separation loop, after the download (and after
    earlier regions' stems were uploaded), so it surfaced as a 500 model failure.
    """

    class _NoS3:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"S3 was called ({name}) before the request was validated")

    @pytest.mark.parametrize(
        ("regions", "match"),
        [
            ([{"startMs": 0, "endMs": 1000}, "region"], r"regions\[1\] must be an object"),
            ([{"startMs": "soon", "endMs": 1000}], "whole milliseconds"),
            ([{"startMs": 5000, "endMs": 1000}], r"0 <= startMs < endMs"),
            ([{"startMs": -1, "endMs": 1000}], r"0 <= startMs < endMs"),
        ],
    )
    def test_a_bad_region_fails_before_the_download(
        self, monkeypatch: pytest.MonkeyPatch, regions: list[Any], match: str
    ) -> None:
        monkeypatch.setattr(mod, "s3", self._NoS3())
        body = json.dumps(
            {
                "input": {"audioUri": "s3://b/k", "regions": regions},
                "output": {"resultPrefix": "s3://b/p"},
            }
        ).encode()
        with pytest.raises(mod.ContractError, match=match):
            mod.handle_invocation(body)

    def test_open_ended_and_whole_file_regions_are_accepted(self) -> None:
        assert mod._region_bounds([{"startMs": 3000, "endMs": 0}, {}]) == [(3000, 0), (0, 0)]
