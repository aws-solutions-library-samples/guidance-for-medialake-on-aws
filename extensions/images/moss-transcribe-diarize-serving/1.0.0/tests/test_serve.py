"""Tests for serve.handle_invocation and the startup digest gate — MOSS serving.

WHAT THESE EXIST TO CATCH

The request path and the fail-closed startup check, driven on CPU with a stubbed model and
stubbed S3 so no torch, transformers, MOSS package or GPU is needed. The things pinned here
are the ones that are decisions encoded in serve.py and would otherwise only surface on a GPU
endpoint (an 8 GB rebuild per discovery):

  * a request with more than one region is a caller fault (422), not a concatenated timeline;
  * audio that is not 16 kHz mono is refused before inference;
  * the window's region start is added back to every timestamp (asset time);
  * token exhaustion and an unparsable remainder become COMPLETED acks with the right
    incomplete_reason, not failures;
  * the ack has the I1 shape;
  * a remote-code file whose digest does not match the reviewed pin fails closed;
  * logs never carry transcript text, prompts or URLs.

"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import pathlib
import sys
import types
from typing import Any

import pytest

# boto3 builds a client at import and needs a region even though no call is made.
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

_SRC = pathlib.Path(__file__).resolve().parents[1] / "src"

# soundfile is present only in the built image; serve.py imports it lazily, but _read_region
# calls it, so a stub module stands in for the non-16k / mono / crop reads the tests drive.
_sf_stub = types.ModuleType("soundfile")
_sf_stub.reads = []  # (start, stop) of every read, for the ranged-read assertion


def _sf_info(path):  # noqa: ARG001
    data, rate = _sf_stub._next_read
    channels = 2 if getattr(data, "ndim", 1) == 2 else 1
    return types.SimpleNamespace(samplerate=rate, channels=channels, frames=len(data))


def _sf_read(path, start=0, stop=None, dtype="float32", always_2d=False):  # noqa: ARG001
    data, rate = _sf_stub._next_read  # set per test
    _sf_stub.reads.append((start, stop))
    return data[start:stop], rate


_sf_stub.info = _sf_info
_sf_stub.read = _sf_read
_sf_stub.write = lambda *a, **k: None  # noqa: ARG005
_sf_stub._next_read = ([0.0] * 16000, 16000)
sys.modules["soundfile"] = _sf_stub


def _load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# moss_core must be importable under its own name for serve.py's `import moss_core`.
sys.path.insert(0, str(_SRC))
core = _load("moss_core", _SRC / "moss_core.py")
serve = _load("serve", _SRC / "serve.py")


class _FakeS3:
    """Just enough S3 to feed a window and observe what the wrapper writes."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def download_file(self, _bucket: str, _key: str, dest: str) -> None:
        pathlib.Path(dest).write_bytes(b"RIFF")

    def put_object(self, **kwargs: Any) -> None:
        self.objects[kwargs["Key"]] = kwargs["Body"]


def _ndarray(n: int):
    """A length-only stand-in: _read_region uses len() and ndim via getattr."""

    class _Arr(list):
        ndim = 1

        def __getitem__(self, item):
            result = list.__getitem__(self, item)
            if isinstance(item, slice):
                out = _Arr(result)
                return out
            return result

    return _Arr([0.0] * n)


def _request(**over) -> bytes:
    body = {
        "jobId": "job-1",
        "input": {"audioUri": "s3://pipeline/window.wav"},
        "output": {"resultPrefix": "s3://pipeline/out/job-1"},
    }
    body.update(over)
    return json.dumps(body).encode()


def _stub_infer(text: str, generated_tokens: int = 50):
    def _infer(samples, seconds, budget, language):  # noqa: ARG001
        return {
            "text": text,
            "generated_tokens": generated_tokens,
            "inference_seconds": 1.0,
            "peak_gpu_memory_bytes": 1,
            "peak_host_memory_bytes": 1,
            "gpu": "A10G",
            "warm": True,
        }

    return _infer


@pytest.fixture(autouse=True)
def _fake_s3(monkeypatch: pytest.MonkeyPatch) -> _FakeS3:
    fake = _FakeS3()
    monkeypatch.setattr(serve, "s3", fake)
    # 16 kHz mono, 12 s by default.
    _sf_stub._next_read = (_ndarray(16000 * 12), 16000)
    return fake


class TestRequestPath:
    def test_a_well_formed_request_writes_a_valid_document_and_returns_the_ack(
        self, _fake_s3: _FakeS3
    ) -> None:
        raw = "[0.5][S01]good evening[3.2][3.4][S02]thanks for having me[6.9]"
        ack = serve.handle_invocation(_request(), _infer=_stub_infer(raw))

        assert ack["status"] == "COMPLETED"
        assert ack["resultUri"] == "s3://pipeline/out/job-1/result.json"
        assert ack["summary"]["status"] == "complete"
        assert ack["summary"]["segmentCount"] == 2
        assert ack["summary"]["speakerCount"] == 2

        doc = json.loads(_fake_s3.objects["out/job-1/result.json"])
        assert doc["schema"] == "speech-transcript.v1"
        # Validate against the contract's own validator when present.
        repo = pathlib.Path(__file__).resolve().parents[5]
        vpath = repo / "contracts" / "speech-transcript" / "validate.py"
        if vpath.is_file():
            v = _load("spv", vpath)
            assert v.validate_document(doc) == [], v.validate_document(doc)

    def test_region_start_is_added_back_to_every_timestamp(self, _fake_s3: _FakeS3) -> None:
        # A 90 s window starting at 120 s in the asset. Model times are window-relative.
        _sf_stub._next_read = (_ndarray(16000 * 210), 16000)  # 210 s asset
        raw = "[1.0][S01]hello[5.0]"
        serve.handle_invocation(
            _request(
                input={
                    "audioUri": "s3://p/w.wav",
                    "regions": [{"startMs": 120000, "endMs": 210000}],
                }
            ),
            _infer=_stub_infer(raw),
        )
        doc = json.loads(_fake_s3.objects["out/job-1/result.json"])
        seg = doc["segments"][0]
        assert seg["start"] == pytest.approx(121.0)
        assert seg["end"] == pytest.approx(125.0)
        assert doc["timeline"]["region"] == {"start": 120.0, "end": 210.0}

    def test_only_the_regions_frames_are_decoded(self, _fake_s3: _FakeS3) -> None:
        _sf_stub._next_read = (_ndarray(16000 * 210), 16000)
        _sf_stub.reads.clear()
        samples, start, end, total = serve._read_region(
            pathlib.Path("/unused.wav"), [{"startMs": 120000, "endMs": 150000}]
        )
        assert _sf_stub.reads == [(120 * 16000, 150 * 16000)]
        assert len(samples) == 30 * 16000
        assert (start, end, total) == (120.0, 150.0, 210.0)

    def test_concurrent_invocations_never_overlap_on_the_gpu(self, monkeypatch) -> None:
        import threading
        import time as _time

        active, peak = [0], [0]

        def _fake_locked(samples, budget):  # noqa: ARG001
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            _time.sleep(0.05)
            active[0] -= 1
            return {}

        monkeypatch.setattr(serve, "_MODEL", object())
        monkeypatch.setattr(serve, "_PROCESSOR", object())
        monkeypatch.setattr(serve, "_run_locked", _fake_locked)
        threads = [
            threading.Thread(target=serve.run_inference, args=([0.0], 1.0, 5120, None))
            for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert peak[0] == 1

    def test_more_than_one_region_is_refused(self) -> None:
        with pytest.raises(serve.ContractError, match="one region"):
            serve.handle_invocation(
                _request(
                    input={
                        "audioUri": "s3://p/w.wav",
                        "regions": [
                            {"startMs": 0, "endMs": 1000},
                            {"startMs": 2000, "endMs": 3000},
                        ],
                    }
                ),
                _infer=_stub_infer("[0][S01]x[1]"),
            )

    def test_non_16k_audio_is_refused(self) -> None:
        _sf_stub._next_read = (_ndarray(44100 * 2), 44100)
        with pytest.raises(serve.ContractError, match="16000 Hz"):
            serve.handle_invocation(_request(), _infer=_stub_infer("[0][S01]x[1]"))

    def test_non_mono_audio_is_refused(self) -> None:
        class _Stereo(list):
            ndim = 2

        _sf_stub._next_read = (_Stereo([[0.0, 0.0]] * 16000), 16000)
        with pytest.raises(serve.ContractError, match="mono"):
            serve.handle_invocation(_request(), _infer=_stub_infer("[0][S01]x[1]"))

    def test_token_exhaustion_is_a_completed_incomplete_ack(self, _fake_s3: _FakeS3) -> None:
        # generated_tokens >= budget -> exhausted. The budget for 12 s is the floor 5120.
        ack = serve.handle_invocation(
            _request(), _infer=_stub_infer("[0.5][S01]cut off here", generated_tokens=5120)
        )
        assert ack["status"] == "COMPLETED"
        assert ack["summary"]["status"] == "incomplete"
        assert ack["summary"]["incompleteReason"] == "token_budget_exhausted"

    def test_an_unparsable_remainder_is_parse_error(self, _fake_s3: _FakeS3) -> None:
        # Text that produces no segments but is non-empty -> parse_error.
        ack = serve.handle_invocation(
            _request(),
            _infer=_stub_infer("this is not timestamped output at all", generated_tokens=20),
        )
        assert ack["status"] == "COMPLETED"
        assert ack["summary"]["status"] == "incomplete"
        assert ack["summary"]["incompleteReason"] == "parse_error"

    def test_an_override_max_new_tokens_is_accepted(self, _fake_s3: _FakeS3) -> None:
        serve.handle_invocation(
            _request(options={"maxNewTokens": 8192}),
            _infer=_stub_infer("[0.5][S01]hi[2.0]", generated_tokens=50),
        )
        doc = json.loads(_fake_s3.objects["out/job-1/result.json"])
        assert doc["metrics"]["max_new_tokens"] == 8192


class TestContractFaults:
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
        with pytest.raises(serve.ContractError, match=match):
            serve.handle_invocation(body, _infer=_stub_infer("[0][S01]x[1]"))


class TestRemoteCodeGate:
    """trust_remote_code=True must only ever run the reviewed files."""

    def _stage(self, tmp_path: pathlib.Path, tamper: str | None = None) -> pathlib.Path:
        model_dir = tmp_path / "model"
        model_dir.mkdir()
        for filename in serve.REMOTE_CODE_DIGESTS:
            content = f"# {filename}\n".encode()
            (model_dir / filename).write_bytes(content)
            if filename != tamper:
                serve.REMOTE_CODE_DIGESTS[filename] = hashlib.sha256(content).hexdigest()
        return model_dir

    def test_matching_digests_pass(
        self, tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Rewrite the expected digests to match the staged stub files, then verify passes.
        saved = dict(serve.REMOTE_CODE_DIGESTS)
        try:
            model_dir = self._stage(tmp_path)
            serve.verify_remote_code(model_dir)  # must not raise
        finally:
            serve.REMOTE_CODE_DIGESTS.clear()
            serve.REMOTE_CODE_DIGESTS.update(saved)

    def test_a_tampered_file_fails_closed(self, tmp_path: pathlib.Path) -> None:
        saved = dict(serve.REMOTE_CODE_DIGESTS)
        try:
            model_dir = self._stage(tmp_path, tamper="modeling_moss_transcribe_diarize.py")
            # Point the tampered file's expected digest at the WRONG value.
            serve.REMOTE_CODE_DIGESTS["modeling_moss_transcribe_diarize.py"] = "0" * 64
            with pytest.raises(serve.ModelError, match="reviewed digest"):
                serve.verify_remote_code(model_dir)
        finally:
            serve.REMOTE_CODE_DIGESTS.clear()
            serve.REMOTE_CODE_DIGESTS.update(saved)

    def test_a_missing_file_fails_closed(self, tmp_path: pathlib.Path) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        with pytest.raises(serve.ModelError, match="missing from the model mount"):
            serve.verify_remote_code(empty)


class TestLogHygiene:
    def test_logs_never_carry_transcript_text_prompts_or_urls(
        self, _fake_s3: _FakeS3, caplog: pytest.LogCaptureFixture
    ) -> None:
        secret_text = "CONFIDENTIAL SPOKEN CONTENT that must never be logged"
        raw = f"[0.5][S01]{secret_text}[3.2]"
        with caplog.at_level(logging.INFO, logger="moss-transcribe-diarize-serving"):
            serve.handle_invocation(
                _request(input={"audioUri": "s3://secret-bucket/private-key.wav"}),
                _infer=_stub_infer(raw),
            )
        logged = "\n".join(r.getMessage() for r in caplog.records)
        assert secret_text not in logged
        assert "secret-bucket" not in logged
        assert "private-key" not in logged


class TestContainerDigest:
    DIGEST = "sha256:" + "a" * 64

    def test_derived_from_the_serving_image_uri(self) -> None:
        uri = f"123456789012.dkr.ecr.us-east-1.amazonaws.com/m2-dev-pipeline-nodes@{self.DIGEST}"
        assert serve.container_digest_from_env({"SERVING_IMAGE_URI": uri}) == self.DIGEST

    def test_an_explicit_value_wins(self) -> None:
        env = {"CONTAINER_DIGEST": "sha256:explicit", "SERVING_IMAGE_URI": f"r@{self.DIGEST}"}
        assert serve.container_digest_from_env(env) == "sha256:explicit"

    @pytest.mark.parametrize(
        "uri", ["", "repo:1.0.0", "repo@sha256:short", "dummy-value-for-/m2/dev/image"]
    )
    def test_anything_unpinned_yields_nothing_rather_than_a_wrong_digest(self, uri) -> None:
        assert serve.container_digest_from_env({"SERVING_IMAGE_URI": uri}) == ""


class TestRemoteCodeModuleCache:
    """trust_remote_code copies modules into HF_MODULES_CACHE; HF_HOME is read-only."""

    def test_the_cache_is_a_fresh_private_writable_dir_outside_the_model_mount(self) -> None:
        env: dict[str, str] = {}
        cache = serve.prepare_modules_cache(env)
        assert env["HF_MODULES_CACHE"] == str(cache)
        assert cache.is_dir() and not any(cache.iterdir())
        assert (cache.stat().st_mode & 0o777) == 0o700
        assert not str(cache).startswith(str(serve.MODEL_DIR))
        (cache / "probe").write_text("x")  # writable

    def test_copied_modules_matching_their_digests_pass(self, tmp_path, monkeypatch) -> None:
        sub = tmp_path / "transformers_modules" / "model"
        sub.mkdir(parents=True)
        (sub / "modeling_moss_transcribe_diarize.py").write_bytes(b"ok")
        monkeypatch.setitem(
            serve.REMOTE_CODE_DIGESTS,
            "modeling_moss_transcribe_diarize.py",
            serve.hashlib.sha256(b"ok").hexdigest(),
        )
        serve.verify_cached_modules(tmp_path)

    def test_a_tampered_cached_module_fails_closed(self, tmp_path) -> None:
        (tmp_path / "modeling_moss_transcribe_diarize.py").write_bytes(b"tampered")
        with pytest.raises(serve.ModelError, match="cached module"):
            serve.verify_cached_modules(tmp_path)

    def test_an_empty_cache_fails_closed(self, tmp_path) -> None:
        with pytest.raises(serve.ModelError, match="no remote-code modules"):
            serve.verify_cached_modules(tmp_path)


def test_an_under_budget_run_with_a_long_silent_tail_is_an_early_stop(_fake_s3: _FakeS3) -> None:
    _sf_stub._next_read = (_ndarray(16000 * 2700), 16000)  # 45-minute region
    ack = serve.handle_invocation(
        _request(), _infer=_stub_infer("[0.5][S01]hello[2000.0]", generated_tokens=900)
    )
    assert ack["summary"]["status"] == "incomplete"
    assert ack["summary"]["incompleteReason"] == "early_stop"
    doc = json.loads(_fake_s3.objects["out/job-1/result.json"])
    assert doc["warnings"][0]["code"] == "early_stop"


def test_a_budget_cut_still_reports_token_budget_exhausted(_fake_s3: _FakeS3) -> None:
    _sf_stub._next_read = (_ndarray(16000 * 2700), 16000)
    budget = serve.moss_core.token_budget(2700.0)
    ack = serve.handle_invocation(
        _request(), _infer=_stub_infer("[0.5][S01]hello[2000.0]", generated_tokens=budget)
    )
    assert ack["summary"]["incompleteReason"] == "token_budget_exhausted"


def test_the_image_reports_its_own_version_in_provenance() -> None:
    """IMAGE_VERSION names this directory's version, in the Dockerfile and serve.py's default."""
    import re

    version_dir = pathlib.Path(__file__).resolve().parents[1]
    expected = f"moss-transcribe-diarize-serving/{version_dir.name}"
    dockerfile = (version_dir / "Dockerfile").read_text()
    match = re.search(r"IMAGE_VERSION=(\S+)", dockerfile)
    assert match is not None and match.group(1) == expected
    serve_src = (version_dir / "src" / "serve.py").read_text()
    match = re.search(r'os\.environ\.get\("IMAGE_VERSION", "([^"]+)"\)', serve_src)
    assert match is not None and match.group(1) == expected
    manifest = json.loads((version_dir / "image-manifest.json").read_text())
    assert manifest["version"] == version_dir.name
