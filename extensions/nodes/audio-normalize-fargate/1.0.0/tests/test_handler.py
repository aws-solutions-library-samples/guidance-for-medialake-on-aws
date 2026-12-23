"""Tests for what is specific to the audio-normalize-fargate node.

This node has no handler of its own: its image runs ``audio-normalize``'s ``src/``, so
the handler behaviour (ffmpeg, S3 publish, identity, reuse, clipping) is tested once, in
``audio-normalize/1.0.0/tests/test_handler.py``. This file holds the checks that differ
per node: the image, the runtime and the manifest, plus the declared-output check that
``extensions/nodes/tests/test_declared_outputs_are_checked_against_the_handler.py``
requires of every node that declares an output schema.
"""

from __future__ import annotations

import json
import logging
import pathlib
import re
import subprocess

import handler as h
import pytest
from node_middleware import NodeContext, NodeInput

_PRESIGNED = (
    "https://src.s3.us-east-1.amazonaws.com/orig.wav"
    "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=deadbeef"
    "&X-Amz-Security-Token=tok"
)

_FFMPEG_STDERR = (
    "Input #0, wav, from 'source.wav':\n"
    "  Duration: 00:03:25.43, bitrate: 1411 kb/s\n"
    "  Stream #0:0: Audio: pcm_s16le ([1][0][0][0] / 0x0001), 44100 Hz, stereo\n"
    "Output #0, wav, to 'normalized.wav':\n"
)

#: Probe banner for a source with NO audio stream (silent clip / screen recording).
_FFMPEG_STDERR_VIDEO_ONLY = (
    "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'source.mp4':\n"
    "  Duration: 00:00:10.00, start: 0.000000, bitrate: 789 kb/s\n"
    "  Stream #0:0[0x1](und): Video: h264 (High), yuv420p, 640x360, 25 fps\n"
    "At least one output file must be specified\n"
)

#: ffmpeg must read a numeric loopback URL — the static build cannot resolve
#: hostnames in the Lambda container.
_LOOPBACK_URL = re.compile(r"^http://127\.0\.0\.1:\d+/source$")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class _FakeS3Client:
    """Fake S3 client exposing only the calls the streaming node may make."""

    def __init__(self, body: bytes = b"SOURCEBYTES") -> None:
        self.body = body

    def head_object(self, Bucket: str, Key: str):  # noqa: N803 — boto3 naming
        return {"ContentLength": len(self.body)}

    def get_object(self, Bucket: str, Key: str, Range: str | None = None):  # noqa: N803
        import io

        if Range is None:
            return {"Body": io.BytesIO(self.body), "ContentLength": len(self.body)}
        spec = Range.split("=", 1)[1]
        start_s, _, end_s = spec.partition("-")
        start = int(start_s)
        end = int(end_s) if end_s else len(self.body) - 1
        end = min(end, len(self.body) - 1)
        chunk = self.body[start : end + 1]
        return {
            "Body": io.BytesIO(chunk),
            "ContentLength": len(chunk),
            "ContentRange": f"bytes {start}-{end}/{len(self.body)}",
        }

    # Deliberately NO download_file: the source must never be staged on /tmp.


class _FakeS3:
    """Records publish_managed_file calls (the sanctioned publish path)."""

    def __init__(self) -> None:
        self.client = _FakeS3Client()
        self.published: list[dict] = []

    def publish_managed_file(
        self,
        *,
        instance_id: str,
        name: str,
        path: str,
        content_type: str,
        destination_uri: str,
    ) -> str:
        with open(path, "rb") as f:
            body = f.read()
        self.published.append(
            {
                "instance_id": instance_id,
                "name": name,
                "path": path,
                "body": body,
                "content_type": content_type,
                "destination_uri": destination_uri,
            }
        )
        return destination_uri


def _ctx(config: dict) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="audio-normalize",
        instance_id="n_norm0001",
        version="2.0.0",
        config=config,
        s3=_FakeS3(),
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


@pytest.fixture(autouse=True)
def _fake_ffmpeg(monkeypatch):
    """Fake the ffmpeg binary + subprocess run: writes the output file itself.

    Captures every transcode invocation (probe invocations — ``-i`` last —
    are answered with the audio banner and captured separately).
    """
    monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")

    captured: dict = {"transcodes": [], "probes": []}

    def _fake_run(args: list[str]) -> subprocess.CompletedProcess:
        if args[-2] == "-i":  # probe: banner only, non-zero exit like real ffmpeg
            captured["probes"].append(args)
            return subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR
            )
        captured["transcodes"].append(args)
        with open(args[-1], "wb") as f:
            f.write(b"WAVBYTES")
        return subprocess.CompletedProcess(
            args=args, returncode=0, stdout="", stderr=_FFMPEG_STDERR
        )

    monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
    return captured


class _FakeAssets:
    """resolve_subject double answering a source/original on an intake bucket."""

    def __init__(
        self,
        *,
        error: Exception | None = None,
        uri: str | None = None,
        reps: list[dict] | None = None,
    ) -> None:
        self.calls: list[dict] = []
        self.error = error
        self.uri = uri if uri is not None else "s3://intake/tenants/t-1/a-1/master.mxf"
        self.reps = reps or []
        self.list_calls: list[str] = []

    def list_representations(self, asset_id: str) -> list[dict]:
        self.list_calls.append(asset_id)
        return list(self.reps)

    def resolve_subject(self, asset_id: str, *, accepts: list[str], **kwargs):
        from node_middleware.assets import ResolvedComponent, ResolvedSubject

        self.calls.append({"asset_id": asset_id, "accepts": list(accepts)})
        if self.error is not None:
            raise self.error
        return ResolvedSubject(
            asset_id=asset_id,
            representation_id="rep-src-4",
            purpose="source/original",
            purpose_requested=list(accepts),
            structure="single_file",
            primary_component_id="comp-1",
            components=[
                ResolvedComponent(component_id="comp-1", role="primary", kind="video", uri=self.uri)
            ],
            version_id="ver-4",
            _signed=False,
        )


def _run(**config):
    """Run the node with the fixture source, returning its NodeOutput."""
    ctx = _ctx({"asset_id": "a-1", **config})
    return h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.wav"}}))


def _existing_asr_rep(asset_id: str = "asset-9", *, derived_from: str = "rep-src-4") -> dict:
    rep_id = h.rep_identity.role_representation_id(
        "t-1", asset_id, h.rep_identity.ROLE_AUDIO_ASR_DERIVATIVE
    )
    return {
        "representationId": rep_id,
        "purposes": ["analysis/speech"],
        "currentVersionId": "ver-2",
        "sizeBytes": 3_200_000,
        "technical": {"profile": "wav-16000-1ch", "durationSeconds": 100.5, "sha256": "sha-asr"},
        "derivedFrom": {"representationId": derived_from},
        "components": [
            {
                "componentId": "c1",
                "contentHash": "sha-asr",
                "locations": [
                    {
                        "provider": "s3",
                        "uri": "s3://derived-bucket/tenant/t-1/assets/asset-9/representations/x/asr-16k-mono.wav",
                    }
                ],
            }
        ],
    }


_ASR_ONLY = {"asset_id": "asset-9", "emit_asr_derivative": True, "emit_analysis_master": False}


class TestTheImageShipsTheLambdaNodesSource:
    """This node holds no handler of its own: its image copies audio-normalize's ``src/``.

    One source means a fix to the handler reaches both runtimes; gate G28 refuses a second
    copy, and the container buildspec hashes the copied tree so the image rebuilds.
    The Dockerfile must still name exactly one node version, or an old handler ships
    under this tag (found in extract-lower-third-frames).
    """

    def _version_root(self):
        return pathlib.Path(__file__).resolve().parents[1]

    def _source(self):
        return f"extensions/nodes/audio-normalize/{self._version_root().name}/src"

    def test_the_image_copies_the_lambda_nodes_handler_and_requirements(self):
        dockerfile = (self._version_root() / "Dockerfile").read_text()
        assert f"COPY {self._source()}/ ${{LAMBDA_TASK_ROOT}}/" in dockerfile
        assert f"COPY {self._source()}/requirements.txt /tmp/requirements.txt" in dockerfile

    def test_the_copied_source_exists(self):
        source = self._version_root().parents[3] / self._source()
        assert (source / "handler.py").is_file()
        assert (source / "requirements.txt").is_file()

    def test_this_node_holds_no_source_of_its_own(self):
        assert not (self._version_root() / "src").exists()

    def test_no_other_node_version_is_referenced(self):
        dockerfile = (self._version_root() / "Dockerfile").read_text()
        referenced = {
            f"{m.group(1)}/{m.group(2)}"
            for m in re.finditer(
                r"extensions/nodes/(audio-normalize[a-z-]*)/(\d+\.\d+\.\d+)/", dockerfile
            )
        }
        assert referenced == {f"audio-normalize/{self._version_root().name}"}


class TestItRunsOnFargate:
    """2.0.0's whole change is the runtime: the manifest, the image and the state settings
    must agree on ECS Fargate, or the image boots the Lambda RIC inside a task (and waits
    forever for an invoke) while the state machine waits for a task token."""

    def _version_root(self):
        return pathlib.Path(__file__).resolve().parents[1]

    def _manifest(self):
        return json.loads((self._version_root() / "node-manifest.json").read_text())

    def test_the_manifest_declares_the_fargate_pattern(self):
        assert self._manifest()["execution_pattern"] == "ecs_fargate"

    def test_the_image_runs_the_ecs_runtime_adapter_not_the_lambda_ric(self):
        dockerfile = (self._version_root() / "Dockerfile").read_text()
        assert 'ENTRYPOINT ["python", "-m", "node_middleware.ecs_entrypoint"]' in dockerfile
        assert 'CMD ["handler.handler"]' not in dockerfile
        assert 'ENV PYTHONPATH="${LAMBDA_TASK_ROOT}"' in dockerfile

    def test_the_state_wall_clock_and_heartbeat_are_settings(self):
        params = {p["name"]: p for p in self._manifest()["parameters"]}
        assert params["timeout_seconds"]["default"] == 14400
        assert params["heartbeat_seconds"]["default"] == 600
        assert self._manifest()["compute"]["timeout_seconds"] == 14400

    def test_the_declared_output_is_the_lambda_nodes(self):
        """The declared-output tests in audio-normalize check the handler's output against
        its manifest. They cover this node only while the declared outputs are equal."""
        from medialake_node_core.output_contract import declared_output_paths, load_manifest

        root = self._version_root()
        lambda_manifest = load_manifest(
            root.parents[1] / "audio-normalize" / root.name / "node-manifest.json"
        )
        mine = load_manifest(root / "node-manifest.json")
        assert declared_output_paths(mine) == declared_output_paths(lambda_manifest)


# ---------------------------------------------------------------------------
#
# Gate G15 resolves shipped references against output_schema; nothing else holds that
# declaration to what the handler returns. Every shape-changing switch runs here.

from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    declared_output_paths,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")
_DECLARED = declared_output_paths(_MANIFEST)


def _children(root: str) -> list[str]:
    """Declared paths UNDER ``root`` — absent when ``root`` itself is null."""
    return [p for p in _DECLARED if p.startswith(root + ".")]


#: ``skipped`` is the no-audio branch's own field; every run that had audio lacks it.
_HAD_AUDIO = ["skipped"]
#: The no-audio branch predates ``reused``/``partial`` and does not emit them — a 1.1.0
#: inconsistency the handler's "always present" comment does not match. Recorded rather
#: than fixed here: 1.1.0 is released, so the fix is a new version, and no shipped body
#: reads either field.
_NO_AUDIO_LACKS = ["reused", "partial", *_children("partial")]


class TestTheDeclaredOutputIsTheEmittedOutput:
    def test_master_and_asr_derivative(self, _fake_ffmpeg):
        out = _run(emit_asr_derivative=True)
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=_HAD_AUDIO, label="master + asr"
        )

    def test_master_only(self, _fake_ffmpeg):
        out = _run()
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[*_HAD_AUDIO, *_children("asr_derivative")],
            label="master only",
        )

    def test_asr_only_reused_from_the_catalog(self, _fake_ffmpeg):
        ctx = _ctx({**_ASR_ONLY, "source_representation_id": "rep-src-4"})
        ctx.assets = _FakeAssets(reps=[_existing_asr_rep()])
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/o.mxf"}}))
        assert out.data["reused"] is True
        assert_output_matches_manifest(
            out.data, _MANIFEST, absent_ok=[*_HAD_AUDIO, *_children("normalized")], label="reused"
        )

    def test_video_only_source_skips(self, monkeypatch):
        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(
            h,
            "_run_ffmpeg",
            lambda args: subprocess.CompletedProcess(
                args=args, returncode=1, stdout="", stderr=_FFMPEG_STDERR_VIDEO_ONLY
            ),
        )
        ctx = _ctx({"asset_id": "a-silent", "emit_asr_derivative": True})
        out = h.handler.__wrapped__(ctx, NodeInput(data={"detail": {"uri": "s3://src/silent.mp4"}}))
        assert_output_matches_manifest(
            out.data,
            _MANIFEST,
            absent_ok=[*_NO_AUDIO_LACKS, *_children("normalized"), *_children("asr_derivative")],
            label="skipped",
        )
