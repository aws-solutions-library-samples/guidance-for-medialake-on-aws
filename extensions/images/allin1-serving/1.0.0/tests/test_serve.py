"""Tests for the All-In-One structure server.

WHAT THESE EXIST TO CATCH

The story's whole point is that allin1 must NOT re-run Demucs, and that failure is silent:
if the demix cache is misnamed by one character, allin1 shrugs, separates the audio itself,
returns a perfectly good answer, and doubles the GPU bill. Nothing in the result betrays
it. So the cache layout is asserted here against the shape read out of allin1's own
``demix.py``:

    {demix_dir}/htdemucs/{input filename without extension}/{bass,drums,other,vocals}.wav

with the skip requiring ALL FOUR files. Two properties follow, and both are tested: the
cropped region file and the cache directory must derive from ONE definition, and a partial
stem set must be reported as a miss rather than counted as reuse.

The second silent failure is time. allin1 reports seconds relative to the CROPPED region,
so every section boundary, beat and downbeat has to be rebased by the region's offset. A
mistimed section boundary is still a plausible-looking section boundary.

The third is provenance: the loader is replaced so weights come from the digest-verified
mount instead of HuggingFace. A container that can fetch its own weights makes the
registry's pins meaningless, so the verification is tested including the mismatch path.

NOT covered, and only observable in the built image: that NATTEN's compiled extension
loads against this torch, that CUDA is present, and that allin1's sections are musically
correct. The build-time import check covers the first; the deployed run's
``=> Found N tracks already demixed`` log line is the evidence for the reuse claim.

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

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "src" / "serve.py"
_spec = importlib.util.spec_from_file_location("allin1_serve", _MODULE_PATH)
assert _spec is not None and _spec.loader is not None
mod = importlib.util.module_from_spec(_spec)
sys.modules["allin1_serve"] = mod
_spec.loader.exec_module(mod)

#: Bound under test in TestWholeFileRegionsHaveTwoEncodings; aliased because
#: ``@pytest.mark.parametrize`` arguments are evaluated at import time.
WHOLE_FILE_TOLERANCE_MS = mod.WHOLE_FILE_TOLERANCE_MS


class _Segment:
    """Stand-in for allin1's Segment dataclass (start/end in SECONDS, plus a label)."""

    def __init__(self, start: float, end: float, label: str) -> None:
        self.start = start
        self.end = end
        self.label = label


class _Result:
    """Stand-in for allin1's AnalysisResult."""

    def __init__(self) -> None:
        self.bpm = 128
        self.beats = [0.5, 1.0, 1.5]
        self.downbeats = [0.5]
        self.beat_positions = [1, 2, 3]
        self.segments = [_Segment(0.0, 10.0, "intro"), _Segment(10.0, 30.0, "chorus")]


class _FakeS3:
    """Just enough S3 to observe what the wrapper reads and writes."""

    def __init__(self, master: bytes = b"RIFF" + b"\0" * 64) -> None:
        self.master = master
        self.objects: dict[str, bytes] = {}
        self.downloads: list[tuple[str, str, str]] = []
        self.get_bodies: dict[str, bytes] = {}

    def download_file(self, bucket: str, key: str, dest: str) -> None:
        self.downloads.append((bucket, key, dest))
        pathlib.Path(dest).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(dest).write_bytes(self.master)

    def get_object(self, Bucket: str, Key: str) -> dict:  # noqa: N803 — boto3 signature
        body = self.get_bodies.get(f"{Bucket}/{Key}")
        if body is None:
            raise KeyError(f"no such object {Bucket}/{Key}")

        class _Body:
            def read(self_inner) -> bytes:  # noqa: N805
                return body

        return {"Body": _Body()}

    def put_object(self, **kwargs: Any) -> None:
        self.objects[kwargs["Key"]] = kwargs["Body"]


def _stems(prefix: str = "s3://pipeline/stems/region-000", names: tuple[str, ...] | None = None):
    return {
        name: {"uri": f"{prefix}/{name}.wav", "sizeBytes": 10, "sha256": "d" * 64}
        for name in (names if names is not None else mod.EXPECTED_STEMS)
    }


@pytest.fixture
def env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> _FakeS3:
    """A wrapper wired to temp directories and a fake S3, with allin1 stubbed out."""
    fake = _FakeS3()
    monkeypatch.setattr(mod, "s3", fake)
    monkeypatch.setattr(mod, "DEMIX_DIR", tmp_path / "demix")
    monkeypatch.setattr(mod, "SPEC_DIR", tmp_path / "spec")
    monkeypatch.setattr(mod, "MODEL_DIR", tmp_path / "model")
    monkeypatch.setattr(mod, "_run", lambda args: pathlib.Path(args[-1]).write_bytes(b"RIFF"))
    return fake


@pytest.mark.usefixtures("env")
class TestDemixCacheLayout:
    """The layout allin1 keys its separation skip on. Wrong = silent Demucs re-run."""

    def test_stems_land_in_the_exact_path_allin1_checks(self, tmp_path: pathlib.Path) -> None:
        # From allin1/demix.py: out_dir = demix_dir / 'htdemucs' / path.stem
        assert mod.place_stems(0, _stems()) is True

        expected_dir = tmp_path / "demix" / "htdemucs" / "region-000"
        assert expected_dir.is_dir(), f"expected {expected_dir}"
        for name in mod.EXPECTED_STEMS:
            assert (expected_dir / f"{name}.wav").is_file(), name

    def test_the_cache_directory_and_the_region_filename_share_one_definition(self) -> None:
        # allin1 keys the cache on the INPUT file's Path.stem. If the cropped WAV were
        # named region-0 while the cache directory were region-000, the cache would miss
        # every time and nothing would say so.
        assert mod.region_basename(0) == "region-000"
        assert mod.region_basename(12) == "region-012"

    def test_a_partial_stem_set_is_a_miss_not_reuse(self) -> None:
        # allin1 skips separation only when ALL FOUR are present, so three is a miss.
        # Counting it as reuse would under-report cost and hide a layout regression.
        partial = _stems(names=("bass", "drums", "vocals"))
        assert mod.place_stems(0, partial) is False

    def test_an_empty_stem_set_is_a_miss(self) -> None:
        assert mod.place_stems(0, {}) is False

    def test_a_stem_with_an_unusable_uri_is_skipped_and_makes_it_a_miss(self) -> None:
        stems = _stems()
        stems["vocals"] = {"uri": "not-an-s3-uri"}
        assert mod.place_stems(0, stems) is False

    def test_each_region_gets_its_own_cache_directory(self, tmp_path: pathlib.Path) -> None:
        # Two regions of one asset are different audio. Sharing a directory would have
        # region 1 analysed against region 0's stems — a wrong answer, not a slow one.
        mod.place_stems(0, _stems())
        mod.place_stems(1, _stems(prefix="s3://pipeline/stems/region-001"))
        root = tmp_path / "demix" / "htdemucs"
        assert sorted(p.name for p in root.iterdir()) == ["region-000", "region-001"]


class TestTimeRebasing:
    """allin1 reports region-relative seconds; the asset timeline is what matters."""

    def test_sections_are_rebased_to_asset_time_in_milliseconds(self) -> None:
        out = mod._structure_from_result(_Result(), start_ms=45_000)
        assert out["sections"] == [
            {"startMs": 45_000, "endMs": 55_000, "label": "intro"},
            {"startMs": 55_000, "endMs": 75_000, "label": "chorus"},
        ]

    def test_beats_and_downbeats_are_rebased(self) -> None:
        out = mod._structure_from_result(_Result(), start_ms=45_000)
        assert out["beats"] == [45.5, 46.0, 46.5]
        assert out["downbeats"] == [45.5]

    def test_a_zero_offset_region_is_left_alone(self) -> None:
        out = mod._structure_from_result(_Result(), start_ms=0)
        assert out["sections"][0] == {"startMs": 0, "endMs": 10_000, "label": "intro"}
        assert out["beats"] == [0.5, 1.0, 1.5]

    def test_bpm_and_beat_positions_survive(self) -> None:
        out = mod._structure_from_result(_Result(), start_ms=0)
        assert out["bpm"] == 128
        assert out["beatPositions"] == [1, 2, 3]

    def test_a_result_with_no_segments_yields_an_empty_section_list(self) -> None:
        result = _Result()
        result.segments = []
        out = mod._structure_from_result(result, start_ms=1000)
        assert out["sections"] == []
        assert out["bpm"] == 128


@pytest.mark.usefixtures("env")
class TestStagedCheckpointVerification:
    """Weights come from the verified mount, never from HuggingFace."""

    def _stage(self, model_dir: pathlib.Path, body: bytes = b"ckpt") -> None:
        model_dir.mkdir(parents=True, exist_ok=True)
        names = [f"harmonix-fold{i}-x.pth" for i in range(8)]
        for name in names:
            (model_dir / name).write_bytes(body)
        (model_dir / "provenance.json").write_text(
            json.dumps(
                {
                    "model_id": "allin1-structure",
                    "artifacts": [
                        {
                            "filename": name,
                            "upstream": f"https://huggingface.co/taejunkim/allinone/{name}",
                            "member": "",
                            "sha256": hashlib.sha256(body).hexdigest(),
                        }
                        for name in names
                    ],
                }
            )
        )

    def test_a_complete_verified_bundle_is_accepted(self, tmp_path: pathlib.Path) -> None:
        self._stage(tmp_path / "model")
        assert mod.verify_staged_checkpoints() == 8

    def test_a_digest_mismatch_is_refused(self, tmp_path: pathlib.Path) -> None:
        self._stage(tmp_path / "model")
        # Same length, different bytes: a size check alone would not notice.
        (tmp_path / "model" / "harmonix-fold3-x.pth").write_bytes(b"XXXX")
        with pytest.raises(mod.StructureError, match="pinned digest"):
            mod.verify_staged_checkpoints()

    def test_a_missing_checkpoint_is_refused(self, tmp_path: pathlib.Path) -> None:
        # An ensemble missing a fold is a different model from the one the registry pinned.
        self._stage(tmp_path / "model")
        (tmp_path / "model" / "harmonix-fold5-x.pth").unlink()
        with pytest.raises(mod.StructureError, match="missing from the mount"):
            mod.verify_staged_checkpoints()

    def test_a_mount_with_no_manifest_is_refused(self, tmp_path: pathlib.Path) -> None:
        (tmp_path / "model").mkdir(parents=True, exist_ok=True)
        with pytest.raises(mod.StructureError, match="no _bundle.json or provenance.json"):
            mod.verify_staged_checkpoints()


_REPO_ROOT = pathlib.Path(__file__).resolve().parents[5]


def _load_stage_bundle():
    spec = importlib.util.spec_from_file_location(
        "stage_bundle_for_allin1", _REPO_ROOT / "scripts" / "model_runtime" / "stage_bundle.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before exec: its dataclasses resolve their module through sys.modules.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _model_package_served_here() -> pathlib.Path:
    """The newest allin1-structure release served by THIS image version."""
    root = _REPO_ROOT / "extensions" / "models" / "allin1-structure"
    image = f"extensions/images/allin1-serving/{_MODULE_PATH.parents[1].name}"
    for version in sorted(
        (p for p in root.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda p: tuple(int(x) for x in p.name.split(".")),
        reverse=True,
    ):
        if image in (version / "manifest.yaml").read_text():
            return version / "manifest.yaml"
    raise AssertionError(f"no allin1-structure release is served by {image}")


@pytest.mark.usefixtures("env")
class TestRuntimeStagedMount:
    """The contract with the runtime model staging (scripts/model_runtime/stage_bundle.py).

    The image used to require the CDK-era ``provenance.json``; the runtime staging writes
    the weights beside ``_bundle.json`` and nothing else, so every runtime installation of
    allin1-structure failed at container start and ended PROVISION_FAILED.
    """

    @pytest.fixture
    def digest(self, env: _FakeS3) -> str:
        stage = _load_stage_bundle()
        pins = stage.weight_pins(stage.load_manifest(_model_package_served_here()))
        mod.MODEL_DIR.mkdir(parents=True, exist_ok=True)
        entries = []
        for pin in pins:
            body = f"weights for {pin.path}".encode()
            (mod.MODEL_DIR / pin.path).write_bytes(body)
            entries.append((pin.path, hashlib.sha256(body).hexdigest(), len(body)))
        (mod.MODEL_DIR / stage.BUNDLE_MANIFEST_FILE).write_bytes(
            stage.canonical_bundle_manifest(entries)
        )
        return stage.bundle_digest(entries)

    def test_a_runtime_staged_mount_passes_the_whole_startup_check(self, digest: str) -> None:
        import model_bundle

        verified = model_bundle.verify_from_env(
            mod.MODEL_DIR, {model_bundle.BUNDLE_DIGEST_ENV: digest}
        )
        assert len(verified) == 8
        assert mod.verify_staged_checkpoints() == 8

    @pytest.mark.usefixtures("digest")
    def test_a_tampered_runtime_checkpoint_is_refused(self) -> None:
        (mod.MODEL_DIR / "harmonix-fold3-i92b7m8p.pth").write_bytes(b"tampered")
        with pytest.raises(mod.StructureError, match="pinned digest"):
            mod.verify_staged_checkpoints()

    @pytest.mark.usefixtures("digest")
    def test_a_missing_runtime_checkpoint_is_refused(self) -> None:
        (mod.MODEL_DIR / "harmonix-fold5-x4z5zeef.pth").unlink()
        with pytest.raises(mod.StructureError, match="missing from the mount"):
            mod.verify_staged_checkpoints()


class TestStemsManifest:
    def test_reads_the_regions_from_a_separation_result(self, env: _FakeS3) -> None:
        manifest = {
            "schema": "audio.separation-result.v1",
            "regions": [{"startMs": 0, "endMs": 30000, "stems": _stems()}],
        }
        env.get_bodies["pipeline/results/job-1/result.json"] = json.dumps(manifest).encode()
        regions = mod.load_stems_manifest("s3://pipeline/results/job-1/result.json")
        assert len(regions) == 1
        assert set(regions[0]["stems"]) == set(mod.EXPECTED_STEMS)

    def test_a_manifest_without_regions_is_an_error(self, env: _FakeS3) -> None:
        env.get_bodies["pipeline/x.json"] = json.dumps({"schema": "x"}).encode()
        with pytest.raises(mod.StructureError, match="no regions list"):
            mod.load_stems_manifest("s3://pipeline/x.json")


class TestInvocation:
    @pytest.fixture
    def run(self, env: _FakeS3, monkeypatch: pytest.MonkeyPatch):
        analyzed: list[pathlib.Path] = []

        def fake_analyze(path: pathlib.Path) -> _Result:
            analyzed.append(path)
            return _Result()

        monkeypatch.setattr(mod, "_analyze_region", fake_analyze)

        def _invoke(body: dict) -> tuple[dict, dict, list[pathlib.Path]]:
            ack = mod.handle_invocation(json.dumps(body).encode())
            manifest = json.loads(env.objects["out/job-1/result.json"])
            return ack, manifest, analyzed

        return _invoke

    def _body(self, **overrides: Any) -> dict:
        body = {
            "jobId": "job-1",
            "input": {"audioUri": "s3://pipeline/master.wav"},
            "output": {"resultPrefix": "s3://pipeline/out/job-1"},
        }
        body.update(overrides)
        return body

    def test_writes_the_result_schema_with_per_region_structure(self, run) -> None:
        _, manifest, _ = run(self._body())
        assert manifest["schema"] == mod.RESULT_SCHEMA
        assert manifest["model"] == mod.MODEL_ID
        assert len(manifest["regions"]) == 1
        region = manifest["regions"][0]
        assert region["bpm"] == 128
        assert region["sections"][0]["label"] == "intro"
        assert region["startMs"] == 0

    def test_an_absent_region_list_means_the_whole_file(self, run) -> None:
        _, manifest, analyzed = run(self._body())
        assert len(analyzed) == 1
        assert analyzed[0].name == "region-000.wav"

    def test_each_region_is_analysed_separately_and_rebased(self, run) -> None:
        _, manifest, analyzed = run(
            self._body(
                input={
                    "audioUri": "s3://pipeline/master.wav",
                    "regions": [
                        {"startMs": 0, "endMs": 30000},
                        {"startMs": 60000, "endMs": 90000},
                    ],
                }
            )
        )
        assert [p.name for p in analyzed] == ["region-000.wav", "region-001.wav"]
        assert manifest["regions"][1]["sections"][0]["startMs"] == 60_000

    def test_stem_reuse_is_recorded_in_the_result_not_only_the_log(self, run, env: _FakeS3) -> None:
        # Whether separation was reused is a cost fact about the job, so the collect node
        # can surface it rather than an operator having to read container logs.
        env.get_bodies["pipeline/sep/result.json"] = json.dumps(
            {"regions": [{"startMs": 0, "endMs": 0, "stems": _stems()}]}
        ).encode()
        ack, manifest, _ = run(
            self._body(
                input={
                    "audioUri": "s3://pipeline/master.wav",
                    "stemsManifestUri": "s3://pipeline/sep/result.json",
                }
            )
        )
        assert manifest["provenance"]["stemsReused"] == 1
        assert manifest["provenance"]["regionsAnalyzed"] == 1
        assert ack["summary"]["stemsReused"] == 1

    def test_an_unreadable_stems_manifest_degrades_cost_not_availability(self, run) -> None:
        # Reuse is an optimisation. A broken hint must not fail a paid analysis that would
        # otherwise succeed by separating for itself.
        ack, manifest, _ = run(
            self._body(
                input={
                    "audioUri": "s3://pipeline/master.wav",
                    "stemsManifestUri": "s3://pipeline/missing.json",
                }
            )
        )
        assert manifest["provenance"]["stemsReused"] == 0
        assert len(manifest["regions"]) == 1

    def test_the_ack_points_at_s3_and_carries_no_payload(self, run) -> None:
        ack, _, _ = run(self._body())
        assert ack["resultUri"] == "s3://pipeline/out/job-1/result.json"
        assert "regions" not in ack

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
            (
                json.dumps(
                    {
                        "input": {"audioUri": "s3://b/k", "stemsManifestUri": 7},
                        "output": {"resultPrefix": "s3://b/p"},
                    }
                ).encode(),
                "must be a string",
            ),
        ],
    )
    def test_malformed_requests_raise_contract_errors(self, body: bytes, match: str) -> None:
        with pytest.raises(mod.ContractError, match=match):
            mod.handle_invocation(body)


class TestRegionAlignment:
    """Reuse pairs the two region lists by INDEX, so the spans must actually agree.

    This is the worst failure available in this wrapper. Placing the stems of a 120-second
    master into the demix cache of a 30-second crop makes allin1 analyse four stems that do
    not correspond to the audio it was given. It returns sections and a BPM, they look
    entirely plausible, and they describe different music. Nothing downstream can tell.
    """

    @pytest.mark.parametrize(
        ("requested", "separated", "aligned"),
        [
            ({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 0}, True),
            ({"startMs": 45000, "endMs": 75000}, {"startMs": 45000, "endMs": 75000}, True),
            # Whole-file stems offered against a cropped request: the real hazard.
            ({"startMs": 0, "endMs": 30000}, {"startMs": 0, "endMs": 0}, False),
            ({"startMs": 45000, "endMs": 75000}, {"startMs": 0, "endMs": 30000}, False),
            # One boundary off is still the wrong audio.
            ({"startMs": 45000, "endMs": 75000}, {"startMs": 45000, "endMs": 74000}, False),
            # Missing keys coalesce to 0, so an empty manifest region matches only a
            # whole-file request.
            ({"startMs": 0, "endMs": 0}, {}, True),
            ({"startMs": 1000, "endMs": 2000}, {}, False),
        ],
    )
    def test_alignment_is_decided_by_the_bounds(
        self, requested: dict, separated: dict, aligned: bool
    ) -> None:
        assert mod.stems_align(requested, separated) is aligned

    def test_mismatched_stems_are_not_placed_and_are_reported_as_a_miss(
        self, env: _FakeS3, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(mod, "_analyze_region", lambda _path: _Result())
        # The manifest offers whole-file stems; the request asks for a 30-second crop.
        env.get_bodies["pipeline/sep/result.json"] = json.dumps(
            {"regions": [{"startMs": 0, "endMs": 0, "stems": _stems()}]}
        ).encode()

        mod.handle_invocation(
            json.dumps(
                {
                    "jobId": "job-1",
                    "input": {
                        "audioUri": "s3://pipeline/master.wav",
                        "regions": [{"startMs": 0, "endMs": 30000}],
                        "stemsManifestUri": "s3://pipeline/sep/result.json",
                    },
                    "output": {"resultPrefix": "s3://pipeline/out/job-1"},
                }
            ).encode()
        )
        manifest = json.loads(env.objects["out/job-1/result.json"])
        assert manifest["provenance"]["stemsReused"] == 0
        # Nothing was downloaded into the cache — a partially filled directory would let a
        # later region's check see stale files.
        assert not (tmp_path / "demix" / "htdemucs" / "region-000").exists()

    def test_aligned_stems_are_still_reused(
        self, env: _FakeS3, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The guard must not break the case the whole story exists for.
        monkeypatch.setattr(mod, "_analyze_region", lambda _path: _Result())
        env.get_bodies["pipeline/sep/result.json"] = json.dumps(
            {"regions": [{"startMs": 45000, "endMs": 75000, "stems": _stems()}]}
        ).encode()

        mod.handle_invocation(
            json.dumps(
                {
                    "jobId": "job-1",
                    "input": {
                        "audioUri": "s3://pipeline/master.wav",
                        "regions": [{"startMs": 45000, "endMs": 75000}],
                        "stemsManifestUri": "s3://pipeline/sep/result.json",
                    },
                    "output": {"resultPrefix": "s3://pipeline/out/job-1"},
                }
            ).encode()
        )
        manifest = json.loads(env.objects["out/job-1/result.json"])
        assert manifest["provenance"]["stemsReused"] == 1


class TestLoaderPatchTargetsTheModuleNotTheFunction:
    """`allin1.analyze` is BOTH a submodule and a function, and the function wins.

    `allin1/__init__.py` does `from .analyze import analyze`, which rebinds the name
    `analyze` in the package namespace to the function and shadows the submodule. So
    `from allin1 import analyze` returns the function, and setting
    `analyze.load_pretrained_model = ...` on it sets an attribute on a function object that
    nothing reads.

    That is not hypothetical — it is what shipped. The patch looked installed, and every
    invocation still went to HuggingFace:

        File ".../allin1/analyze.py", line 124, in analyze
            model = load_pretrained_model(
        huggingface_hub.errors.OfflineModeIsEnabled

    allin1 is not installed where these tests run, so the fixture below builds the same
    shadowing in miniature: a package whose `analyze` attribute is a function while
    `sys.modules['allin1.analyze']` is the module holding the real global. A patch that
    resolves the module correctly moves the module's global; one that goes through the
    package namespace decorates the function and leaves the global alone.
    """

    @pytest.fixture
    def fake_allin1(self, monkeypatch: pytest.MonkeyPatch):
        import types

        def real_loader(*_args, **_kwargs):
            return "HUGGINGFACE"

        analyze_mod = types.ModuleType("allin1.analyze")
        analyze_mod.load_pretrained_model = real_loader

        def analyze_fn(*_args, **_kwargs):  # the shadowing function
            return []

        pkg = types.ModuleType("allin1")
        pkg.analyze = analyze_fn  # <- shadows the submodule, exactly as upstream does

        models_pkg = types.ModuleType("allin1.models")
        allinone = types.ModuleType("allin1.models.allinone")
        allinone.AllInOne = lambda _config: types.SimpleNamespace(
            to=lambda _device: types.SimpleNamespace(
                load_state_dict=lambda _sd: None, eval=lambda: None
            )
        )
        ensemble = types.ModuleType("allin1.models.ensemble")
        ensemble.Ensemble = lambda _members: types.SimpleNamespace(
            to=lambda _device: types.SimpleNamespace(eval=lambda: None)
        )
        loaders = types.ModuleType("allin1.models.loaders")
        loaders.NAME_TO_FILE = {"harmonix-fold0": "harmonix-fold0-x.pth"}
        loaders.ENSEMBLE_MODELS = {"harmonix-all": ["harmonix-fold0"]}

        omegaconf = types.ModuleType("omegaconf")
        omegaconf.OmegaConf = types.SimpleNamespace(create=lambda cfg: cfg)
        torch_mod = types.ModuleType("torch")
        # **_kwargs, not a renamed parameter: the real call is torch.load(path, map_location=...)
        # by KEYWORD, so renaming it to _map_location breaks the call it stands in for.
        torch_mod.load = lambda _path, **_kwargs: {"config": {}, "state_dict": {}}

        for name, module in (
            ("allin1", pkg),
            ("allin1.analyze", analyze_mod),
            ("allin1.models", models_pkg),
            ("allin1.models.allinone", allinone),
            ("allin1.models.ensemble", ensemble),
            ("allin1.models.loaders", loaders),
            ("omegaconf", omegaconf),
            ("torch", torch_mod),
        ):
            monkeypatch.setitem(sys.modules, name, module)
        return analyze_mod, real_loader

    def test_the_modules_global_is_replaced(self, fake_allin1) -> None:
        analyze_mod, real_loader = fake_allin1
        mod._install_local_loader()
        assert analyze_mod.load_pretrained_model is not real_loader

    def test_the_replacement_reads_the_staged_mount(
        self, fake_allin1, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        analyze_mod, _ = fake_allin1
        model_dir = tmp_path / "model"
        model_dir.mkdir()
        (model_dir / "harmonix-fold0-x.pth").write_bytes(b"ckpt")
        monkeypatch.setattr(mod, "MODEL_DIR", model_dir)

        mod._install_local_loader()
        # Returns an assembled ensemble rather than reaching the network.
        assert analyze_mod.load_pretrained_model("harmonix-all", device="cpu") is not None

    def test_a_checkpoint_missing_from_the_mount_is_refused_not_downloaded(
        self, fake_allin1, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        analyze_mod, _ = fake_allin1
        empty = tmp_path / "empty"
        empty.mkdir()
        monkeypatch.setattr(mod, "MODEL_DIR", empty)

        mod._install_local_loader()
        with pytest.raises(mod.StructureError, match="will not download it"):
            analyze_mod.load_pretrained_model("harmonix-all", device="cpu")


class TestWholeFileRegionsHaveTwoEncodings:
    """`{0, 0}` and `{0, duration}` are the same audio and must reuse each other's stems.

    `endMs == 0` means "to the end of the file" — that is what `_crop` implements by
    omitting ffmpeg's `-to`. So a whole-file region can legitimately arrive either way, and
    comparing the raw integers makes them unequal.

    That matters more than it sounds: there is no music detector yet, so EVERY asset in the
    pipeline today is a single whole-file region. Refusing reuse on an encoding difference
    would silently double the cost of the only request shape actually in use — the exact
    class of failure (a permissions/plumbing gap that arrives as a bill) that already bit
    this story once.
    """

    DURATION = 120_050

    @pytest.mark.parametrize(
        ("requested", "separated"),
        [
            ({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 120_050}),
            ({"startMs": 0, "endMs": 120_050}, {"startMs": 0, "endMs": 0}),
            ({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 0}),
            ({"startMs": 0, "endMs": 120_050}, {"startMs": 0, "endMs": 120_050}),
            # endMs absent entirely is the same open-ended claim as 0.
            ({"startMs": 0}, {"startMs": 0, "endMs": 120_050}),
        ],
    )
    def test_both_encodings_of_the_whole_file_align(self, requested: dict, separated: dict) -> None:
        assert mod.stems_align(requested, separated, self.DURATION) is True

    @pytest.mark.parametrize(
        ("requested", "separated"),
        [
            # A real crop is still not the whole file, duration or no duration.
            ({"startMs": 0, "endMs": 30_000}, {"startMs": 0, "endMs": 0}),
            ({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 30_000}),
            # A different start is a different region however the end is written.
            ({"startMs": 45_000, "endMs": 0}, {"startMs": 0, "endMs": 0}),
        ],
    )
    def test_resolving_the_open_end_does_not_make_everything_align(
        self, requested: dict, separated: dict
    ) -> None:
        assert mod.stems_align(requested, separated, self.DURATION) is False

    def test_without_a_duration_identical_encodings_still_align(self) -> None:
        # A failed probe must cost reuse only in the mixed-encoding case, never break the
        # ordinary one.
        assert mod.stems_align({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 0}) is True
        assert (
            mod.stems_align(
                {"startMs": 45_000, "endMs": 75_000}, {"startMs": 45_000, "endMs": 75_000}
            )
            is True
        )

    def test_without_a_duration_mixed_encodings_are_refused_not_guessed(self) -> None:
        # Correct-but-expensive beats plausible-but-wrong: with no duration the wrapper
        # cannot know that 0 and 120050 are the same span, so it declines to assume.
        assert mod.stems_align({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 120_050}) is (
            False
        )

    def test_an_absent_ffprobe_yields_no_duration_rather_than_raising(
        self, monkeypatch, tmp_path
    ) -> None:
        """The probe's contract is "never raise", and absence is a way to fail.

        ``subprocess.run`` raises ``FileNotFoundError`` for a missing binary instead of
        returning non-zero, so handling only the non-zero branch left this able to raise —
        which is precisely how three tests in this file failed on a CI image without
        ffmpeg while passing on any machine that had it. The same gap would have turned a
        stripped runtime image into failed analyses rather than un-normalised bounds.
        """

        def absent(*_args, **_kwargs):
            raise FileNotFoundError(2, "No such file or directory: 'ffprobe'")

        monkeypatch.setattr(mod.subprocess, "run", absent)
        assert mod._probe_duration_ms(tmp_path / "audio.wav") is None

    def test_an_unexecutable_ffprobe_also_yields_no_duration(self, monkeypatch, tmp_path) -> None:
        """PermissionError is the same class of environment fault as absence."""

        def not_executable(*_args, **_kwargs):
            raise PermissionError(13, "Permission denied: 'ffprobe'")

        monkeypatch.setattr(mod.subprocess, "run", not_executable)
        assert mod._probe_duration_ms(tmp_path / "audio.wav") is None

    def test_the_two_measurements_of_one_file_need_not_agree_to_the_millisecond(self) -> None:
        """The dev environment failure, reproduced with its real numbers.

        ffprobe measured the decoded WAV at 120011 ms; the manifest carried 120050 ms from
        the upstream media_info probe of the lossy original. An exact comparison called
        those different regions and re-ran HTDemucs — the precise cost this reuse path
        exists to avoid. 39 ms is not a different span of music.
        """
        probed = 120_011
        assert (
            mod.stems_align({"startMs": 0, "endMs": 0}, {"startMs": 0, "endMs": 120_050}, probed)
            is True
        )
        assert (
            mod.stems_align({"startMs": 0, "endMs": 120_050}, {"startMs": 0, "endMs": 0}, probed)
            is True
        )
        # Neither side has to be the open-ended form for the disagreement to appear.
        assert (
            mod.stems_align(
                {"startMs": 0, "endMs": 120_011}, {"startMs": 0, "endMs": 120_050}, probed
            )
            is True
        )

    @pytest.mark.parametrize("slack", [0, 1, WHOLE_FILE_TOLERANCE_MS])
    def test_an_end_within_tolerance_of_the_duration_is_the_end(self, slack: int) -> None:
        assert (
            mod.stems_align(
                {"startMs": 0, "endMs": 0},
                {"startMs": 0, "endMs": self.DURATION - slack},
                self.DURATION,
            )
            is True
        )

    @pytest.mark.parametrize("slack", [WHOLE_FILE_TOLERANCE_MS + 1, 1_000, 30_000])
    def test_an_end_beyond_tolerance_is_a_different_region(self, slack: int) -> None:
        """The tolerance has a far edge, or it would swallow real crops.

        Reusing whole-file stems for a genuinely shorter region hands allin1 four stems
        that run past the audio it was given, and the beats it returns are then wrong at
        the tail. The bound is set below one beat so no reuse can move a downbeat.
        """
        assert (
            mod.stems_align(
                {"startMs": 0, "endMs": 0},
                {"startMs": 0, "endMs": self.DURATION - slack},
                self.DURATION,
            )
            is False
        )

    def test_the_tolerance_stays_under_one_beat(self) -> None:
        # 250 ms is one beat at 240 BPM. Anything looser could reuse stems that overhang
        # the region by more than a beat, which would misplace the final downbeat.
        assert WHOLE_FILE_TOLERANCE_MS <= 60_000 // 240

    def test_a_whole_file_request_reuses_a_duration_bounded_manifest(
        self, env: _FakeS3, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The end-to-end shape of the fix, through handle_invocation."""
        monkeypatch.setattr(mod, "_analyze_region", lambda _path: _Result())
        monkeypatch.setattr(mod, "_probe_duration_ms", lambda _path: self.DURATION)
        env.get_bodies["pipeline/sep/result.json"] = json.dumps(
            {"regions": [{"startMs": 0, "endMs": self.DURATION, "stems": _stems()}]}
        ).encode()

        mod.handle_invocation(
            json.dumps(
                {
                    "jobId": "job-1",
                    # No regions at all — the whole file, which the wrapper turns into
                    # {0, 0}. The manifest states the duration explicitly.
                    "input": {
                        "audioUri": "s3://pipeline/master.wav",
                        "stemsManifestUri": "s3://pipeline/sep/result.json",
                    },
                    "output": {"resultPrefix": "s3://pipeline/out/job-1"},
                }
            ).encode()
        )
        manifest = json.loads(env.objects["out/job-1/result.json"])
        assert manifest["provenance"]["stemsReused"] == 1
        assert (tmp_path / "demix" / "htdemucs" / "region-000" / "vocals.wav").is_file()

    @pytest.mark.usefixtures("env")
    def test_the_duration_probe_is_skipped_when_no_reuse_was_offered(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # It exists only to compare bounds. Probing when there is nothing to compare is a
        # subprocess per job for no reason.
        calls: list[pathlib.Path] = []
        monkeypatch.setattr(mod, "_analyze_region", lambda _path: _Result())
        monkeypatch.setattr(mod, "_probe_duration_ms", lambda p: calls.append(p) or None)

        mod.handle_invocation(
            json.dumps(
                {
                    "jobId": "job-1",
                    "input": {"audioUri": "s3://pipeline/master.wav"},
                    "output": {"resultPrefix": "s3://pipeline/out/job-1"},
                }
            ).encode()
        )
        assert calls == []
