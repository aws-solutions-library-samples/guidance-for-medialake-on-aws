"""Demucs v4 (htdemucs) separation server.

Same container interface as the phase-0 stub (``/ping`` + ``/invocations`` on 8080) and
the same ``audio.model-request.v1`` contract, so the transport, the job lifecycle and the
collect node do not change when a real model replaces the echo. What changes is that this
one actually demixes.

The output contract is what ``separation-collect`` reads
-------------------------------------------------------
``result.json`` carries ``regions[].stems{name: {uri, sizeBytes, sha256}}`` plus
``sampleRate`` and ``model``. That shape is not incidental: the collect node flattens it
into one copy/register instruction per region×stem, and every field it uses is one this
writes. A stem without a usable ``uri`` is skipped there rather than raised, so a missing
key here would silently lose a stem — which is why each is written and verified before it
is recorded.

Region cropping happens HERE, not by fanning out jobs
----------------------------------------------------
The request carries region hints: the caller says which spans of a long asset contain
music, and this wrapper crops to them internally. One async invocation per asset, not one
per region — a two-hour asset with twelve minutes of music pays for twelve minutes without
paying twelve queue round trips and twelve cold starts. An empty ``regions`` list means
"the whole file is one region", which keeps a single-song input trivial to submit.

Stems are written per region, and each stem's timeline starts at zero
--------------------------------------------------------------------
A stem is the separation of ITS region, so its own timebase is region-relative. The
region's ``startMs`` travels beside it so the collect node can rebase cues to asset time;
without that a multi-song asset would land every cue at the wrong timestamp.

"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import boto3

PORT = 8080
MODEL_ID = "demucs-htdemucs"
MODEL_VERSION = os.environ.get("AUDIO_MODEL_VERSION", "4.1.0")
RESULT_SCHEMA = "audio.separation-result.v1"
#: Where SageMaker mounts the staged checkpoint bundle (AudioModelArtifactBuild's output).
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
#: The Demucs "local repo" assembled from that mount at startup. Writable, and holding
#: only symlinks, so it costs nothing.
MODEL_REPO_DIR = pathlib.Path(os.environ.get("DEMUCS_REPO_DIR", "/tmp/demucs-repo"))
DEMUCS_MODEL_NAME = os.environ.get("DEMUCS_MODEL_NAME", "htdemucs")
#: Explicit rather than left to Demucs' auto-detection. Demucs falls back to CPU when CUDA
#: is unavailable, which on a GPU endpoint is a silent 20x slowdown that still reports
#: success; naming the device makes that condition a hard torch error instead.
DEVICE = os.environ.get("DEMUCS_DEVICE", "cuda")
#: htdemucs' fixed stem set. Named rather than discovered so an unexpected model variant
#: is a loud mismatch instead of a quietly different set of registered representations.
EXPECTED_STEMS = ("bass", "drums", "other", "vocals")
#: The analysis master's rate, and what the stems are written at. The caller guarantees it
#: (audio-normalize produces 44100/2ch), and it is echoed into the manifest because the
#: collect node records it as technical metadata on each registered stem.
SAMPLE_RATE = 44100
_CHUNK = 1024 * 1024

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("demucs-serving")
s3 = boto3.client("s3")


class ContractError(ValueError):
    """The request does not satisfy audio.model-request.v1."""


class SeparationError(RuntimeError):
    """Demucs ran and failed. Distinct from a contract fault so the transport's error
    taxonomy can tell a caller mistake from a model failure."""


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://") or "/" not in uri[5:]:
        raise ContractError(f"not a usable s3:// URI: {uri!r}")
    bucket, _, key = uri[5:].partition("/")
    return bucket, key


def _sha256_of(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _run(args: list[str]) -> None:
    """Run a subprocess, raising with a bounded stderr tail on failure.

    Bounded because ffmpeg and Demucs both echo their input paths, and an unbounded tail
    would put presigned URLs and bucket keys into an error surfaced to a caller.
    """
    result = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
    if result.returncode != 0:
        tail = (result.stderr or "")[-800:]
        raise SeparationError(f"{args[0]} exited {result.returncode}: {tail}")


def _crop(source: pathlib.Path, target: pathlib.Path, start_ms: int, end_ms: int) -> None:
    """Cut one region out of the analysis master, sample-accurately.

    Re-encoded to PCM rather than stream-copied: a copy cuts on container boundaries, and
    a separation whose input is offset by tens of milliseconds from the region it claims
    produces stems whose cues are all slightly wrong.
    """
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(source)]
    if start_ms:
        args += ["-ss", f"{start_ms / 1000:.3f}"]
    if end_ms:
        args += ["-to", f"{end_ms / 1000:.3f}"]
    args += ["-vn", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(target)]
    _run(args)


def _demucs_remote_root() -> pathlib.Path:
    """Locate the installed demucs package's bundled ``remote/`` directory.

    ``find_spec`` rather than ``import demucs``: this runs in the parent process of every
    separation, and importing demucs drags in torch for no reason when all that is wanted
    is a path to a 20-byte YAML file.
    """
    spec = importlib.util.find_spec("demucs")
    if spec is None or not spec.origin:
        raise SeparationError("demucs is not importable in this image")
    return pathlib.Path(spec.origin).parent / "remote"


def _bag_signatures() -> list[str]:
    """The checkpoint signatures the installed demucs bag lists for ``DEMUCS_MODEL_NAME``."""
    import yaml  # noqa: PLC0415 - a demucs dependency, pinned in requirements.lock

    bag = _demucs_remote_root() / f"{DEMUCS_MODEL_NAME}.yaml"
    if not bag.is_file():
        raise SeparationError(f"demucs has no bag definition {bag.name}")
    models = (yaml.safe_load(bag.read_text()) or {}).get("models") or []
    return [str(sig) for sig in models]


def _staged_checkpoints() -> list[tuple[pathlib.Path, str, str]]:
    """``(staged file, expected sha256, Demucs repo filename)`` for each staged checkpoint.

    Two mount layouts exist. The runtime model staging (installations from AI Models >
    Self-hosted) writes the weights beside a canonical ``_bundle.json`` that
    :func:`model_bundle.verify_from_env` has already checked against ``bundleDigest``; it
    carries each file's path, size and SHA-256 but not its upstream URL. The CDK-staged
    mount of AudioModelsStack wrote ``provenance.json`` with the upstream URL instead.
    Reading only ``provenance.json`` made every runtime installation fail at start and
    never become ready.

    From ``_bundle.json`` the repo filename is rebuilt from Demucs' own convention,
    ``<signature>-<first 8 hex of the SHA-256>.th``: the signature from the installed bag
    (``htdemucs.yaml`` lists ``955717e8``), the checksum from the verified digest. That is
    the upstream basename (``955717e8-8726e21a.th``), and Demucs re-checks the checksum
    part against the file on load.
    """
    provenance_path = MODEL_DIR / "provenance.json"
    if provenance_path.is_file():
        artifacts = json.loads(provenance_path.read_text()).get("artifacts") or []
        if not artifacts:
            raise SeparationError(f"{provenance_path} declares no artifacts")
        out = []
        for artifact in artifacts:
            upstream_name = pathlib.PurePosixPath(
                urlsplit(str(artifact.get("upstream") or "")).path
            ).name
            if not upstream_name.endswith(".th"):
                raise SeparationError(
                    f"cannot derive a Demucs repo filename for {artifact.get('filename')}: its "
                    f"pinned upstream {artifact.get('upstream')!r} does not name a .th checkpoint"
                )
            out.append(
                (
                    MODEL_DIR / str(artifact.get("filename") or ""),
                    str(artifact.get("sha256") or ""),
                    upstream_name,
                )
            )
        return out

    bundle_path = MODEL_DIR / "_bundle.json"
    if not bundle_path.is_file():
        raise SeparationError(
            f"no _bundle.json or provenance.json under {MODEL_DIR}: the model data mount is "
            "missing or was not staged, so there is no checkpoint to verify or load"
        )
    checkpoints = [
        f
        for f in json.loads(bundle_path.read_text()).get("files") or []
        if str(f.get("path") or "").endswith(".th")
    ]
    signatures = _bag_signatures()
    if len(checkpoints) != 1 or len(signatures) != 1:
        raise SeparationError(
            f"cannot pair the staged checkpoints {[f.get('path') for f in checkpoints]} with "
            f"the {DEMUCS_MODEL_NAME} bag signatures {signatures}: exactly one of each is needed"
        )
    sha = str(checkpoints[0].get("sha256") or "")
    if len(sha) != 64:
        raise SeparationError(f"{bundle_path} lists no sha256 for {checkpoints[0].get('path')}")
    return [(MODEL_DIR / str(checkpoints[0]["path"]), sha, f"{signatures[0]}-{sha[:8]}.th")]


def _build_model_repo() -> pathlib.Path:
    """Assemble a Demucs LocalRepo from the staged checkpoint, and verify it.

    WHY THIS EXISTS AT ALL

    ``TORCH_HOME`` is not enough. In demucs 4.1.0 ``get_model(name, repo=None)`` tries the
    HuggingFace hub FIRST and falls back to the legacy fbaipublicfiles URL — so an
    unconfigured container reaches the public internet for its weights, and the pinned,
    digest-reviewed checkpoint sitting on the mount is never opened. A pin that the
    runtime routinely bypasses is not a pin. Passing ``--repo`` takes the network out of
    the path entirely: ``LocalRepo`` is the only resolver consulted.

    THE LAYOUT IS DEMUCS', NOT OURS

    ``LocalRepo.scan`` parses each ``<sig>-<checksum>.th`` filename, and ``BagOnlyRepo``
    resolves the name ``htdemucs`` through ``htdemucs.yaml`` (``models: ['955717e8']``).
    Both files therefore have to sit in one directory under those exact names. The
    checkpoint is staged as ``htdemucs.th`` because that is what the registry entry
    reviews, so the symlink here is named from the pinned artifact's own upstream
    basename — ``955717e8-8726e21a.th``. Deriving it rather than hardcoding it means a
    future re-pin to a different checkpoint keeps working without a code change.

    Naming it that way also hands Demucs the digest: it re-checks the ``8726e21a`` in the
    filename against the file's SHA-256 prefix on load. The full digest from the
    staged manifest (``_bundle.json``, or ``provenance.json`` on a CDK-staged mount) is
    verified here first, so a corrupted or swapped mount fails at container start rather
    than mid-separation.
    """
    MODEL_REPO_DIR.mkdir(parents=True, exist_ok=True)
    for staged, expected, repo_name in _staged_checkpoints():
        if not staged.is_file():
            raise SeparationError(f"staged artifact {staged} is missing from the mount")

        actual = _sha256_of(staged)
        if expected and actual != expected:
            raise SeparationError(
                f"{staged.name} does not match its pinned digest: expected {expected}, "
                f"got {actual}. Refusing to separate with an unverified checkpoint."
            )

        target = MODEL_REPO_DIR / repo_name
        if target.is_symlink() or target.exists():
            target.unlink()
        target.symlink_to(staged)
        logger.info("model repo: %s -> %s (sha256 %s verified)", target.name, staged, actual[:12])

    # The bag definition comes from the installed demucs package rather than being staged
    # or restated: it belongs to the code, and a hand-copied `models: [...]` list that
    # disagreed with the installed version would resolve to the wrong checkpoint.
    bag = _demucs_remote_root() / f"{DEMUCS_MODEL_NAME}.yaml"
    if bag.is_file():
        shutil.copy2(bag, MODEL_REPO_DIR / bag.name)
        logger.info("model repo: bag definition %s", bag.name)

    return MODEL_REPO_DIR


def _separate(source: pathlib.Path, outdir: pathlib.Path) -> pathlib.Path:
    """Run Demucs on one cropped region; return the directory holding its stems."""
    outdir.mkdir(parents=True, exist_ok=True)
    _run(
        [
            sys.executable,
            "-m",
            "demucs.separate",
            "-n",
            DEMUCS_MODEL_NAME,
            # Resolve the model ONLY from the verified local repo — never the network.
            "--repo",
            str(MODEL_REPO_DIR),
            "--device",
            DEVICE,
            "--out",
            str(outdir),
            # No output-format flag: WAV is demucs' default, and the stems are analysis
            # inputs for structure and lyrics, so a lossy stem would reintroduce exactly
            # the quality loss the analysis master exists to avoid. (`--wav` is NOT a
            # demucs 4.1.0 flag — the format group is only --flac/--mp3 — and passing it
            # made argparse exit 2 on every invocation.)
            str(source),
        ]
    )
    # demucs writes <out>/<model>/<input stem>/<stem>.wav
    candidates = sorted(outdir.rglob("vocals.wav"))
    if not candidates:
        raise SeparationError(
            f"demucs produced no vocals.wav under {outdir} — the stem layout is not what "
            "this wrapper expects, which usually means a different model name or version"
        )
    return candidates[0].parent


def _upload_stems(
    stem_dir: pathlib.Path, bucket: str, key_prefix: str, region_index: int
) -> dict[str, dict[str, Any]]:
    """Upload one region's stems; return the manifest fragment for them."""
    stems: dict[str, dict[str, Any]] = {}
    for name in EXPECTED_STEMS:
        local = stem_dir / f"{name}.wav"
        if not local.is_file():
            # Recorded as missing rather than raised: htdemucs should always produce all
            # four, and losing one is worth surfacing, but discarding three good stems
            # over it is worse.
            logger.warning("stem %s missing for region %d", name, region_index)
            continue
        key = f"{key_prefix}/region-{region_index:03d}/{name}.wav"
        s3.upload_file(str(local), bucket, key)
        stems[name] = {
            "uri": f"s3://{bucket}/{key}",
            "sizeBytes": local.stat().st_size,
            "sha256": _sha256_of(local),
        }
        logger.info("uploaded %s (%d bytes)", key, stems[name]["sizeBytes"])
    if not stems:
        raise SeparationError(f"no stems were produced for region {region_index}")
    return stems


def _region_bounds(regions: list[Any]) -> list[tuple[int, int]]:
    """``(startMs, endMs)`` of every region, or a :class:`ContractError` for the first bad one.

    Every region is checked before the first S3 call. The image used to read each region's
    bounds inside the separation loop, after downloading the master, so a region that was
    not an object or carried a non-numeric bound failed as a 500 model failure, after the
    download and possibly after earlier regions' stems were uploaded.
    """
    bounds = []
    for index, entry in enumerate(regions):
        if not isinstance(entry, dict):
            raise ContractError(f"request.input.regions[{index}] must be an object")
        try:
            start_ms = int(entry.get("startMs") or 0)
            end_ms = int(entry.get("endMs") or 0)
        except (TypeError, ValueError) as exc:
            raise ContractError(
                f"request.input.regions[{index}] startMs/endMs must be whole milliseconds"
            ) from exc
        if start_ms < 0 or end_ms < 0 or (end_ms and end_ms <= start_ms):
            raise ContractError(
                f"request.input.regions[{index}] needs 0 <= startMs < endMs "
                f"(endMs 0 means the end of the file); got {start_ms}-{end_ms}"
            )
        bounds.append((start_ms, end_ms))
    return bounds


def handle_invocation(body: bytes) -> dict[str, Any]:
    """Separate the requested audio and write result.json. Returns the acknowledgement."""
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict):
        raise ContractError("request body must be a JSON object")

    job_id = str(request.get("jobId") or "")
    audio_uri = str((request.get("input") or {}).get("audioUri") or "")
    if not audio_uri:
        raise ContractError("request.input.audioUri (s3:// URI) is required")
    output = request.get("output") or {}
    result_prefix = str(output.get("resultPrefix") or "")
    if not result_prefix:
        raise ContractError("request.output.resultPrefix (s3:// URI) is required")

    out_bucket, out_prefix = _parse_s3_uri(result_prefix.rstrip("/"))
    src_bucket, src_key = _parse_s3_uri(audio_uri)

    regions = (request.get("input") or {}).get("regions")
    # Type-checked on the RAW value, before any coalescing: `regions or []` silently turns
    # every falsy non-list ({}, "", 0) into "the whole file", so a malformed request would
    # get as far as downloading the master before anything noticed. All contract
    # validation has to complete before the first S3 call.
    if regions is not None and not isinstance(regions, list):
        raise ContractError("request.input.regions must be a list when present")
    # No hints means the whole file. Represented explicitly as one region rather than as a
    # special case, so the manifest shape is identical either way and the collect node has
    # one path.
    if not regions:
        regions = [{"startMs": 0, "endMs": 0}]
    bounds = _region_bounds(regions)

    logger.info("job %s: %d region(s) from %s", job_id, len(regions), audio_uri)

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        master = tmpdir / "master.wav"
        s3.download_file(src_bucket, src_key, str(master))
        logger.info("downloaded %d bytes", master.stat().st_size)

        manifest_regions: list[dict[str, Any]] = []
        for index, (start_ms, end_ms) in enumerate(bounds):
            logger.info("region %d: %d-%d ms", index, start_ms, end_ms)

            cropped = tmpdir / f"region-{index:03d}.wav"
            if start_ms or end_ms:
                _crop(master, cropped, start_ms, end_ms)
            else:
                cropped = master

            stem_dir = _separate(cropped, tmpdir / f"sep-{index:03d}")
            stems = _upload_stems(stem_dir, out_bucket, f"{out_prefix}/stems", index)
            manifest_regions.append({"startMs": start_ms, "endMs": end_ms, "stems": stems})

    manifest = {
        "schema": RESULT_SCHEMA,
        "model": MODEL_ID,
        "sampleRate": SAMPLE_RATE,
        "provenance": {"modelId": MODEL_ID, "modelVersion": MODEL_VERSION},
        "regions": manifest_regions,
    }
    result_key = f"{out_prefix}/result.json"
    s3.put_object(
        Bucket=out_bucket,
        Key=result_key,
        Body=json.dumps(manifest).encode("utf-8"),
        ContentType="application/json",
    )
    result_uri = f"s3://{out_bucket}/{result_key}"
    logger.info("wrote %s", result_uri)

    # The ACK is small on purpose: results live in S3, never in an invocation payload.
    return {
        "schema": "audio.model-ack.v1",
        "resultUri": result_uri,
        "summary": {
            "regionsProcessed": len(manifest_regions),
            "stemsPerRegion": len(EXPECTED_STEMS),
        },
    }


class _Handler(BaseHTTPRequestHandler):
    """SageMaker's container contract: GET /ping, POST /invocations."""

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        logger.info(fmt, *args)

    def _respond(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 — stdlib naming
        if self.path == "/ping":
            self._respond(200, {"status": "ok", "model": MODEL_ID})
            return
        self._respond(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 — stdlib naming
        if self.path != "/invocations":
            self._respond(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        try:
            self._respond(200, handle_invocation(body))
        except ContractError as exc:
            # 4xx: the caller's request is wrong. The transport maps this to a permanent
            # failure rather than retrying a request that cannot succeed.
            logger.warning("contract error: %s", exc)
            self._respond(422, {"error": str(exc), "code": "CONTRACT_ERROR"})
        except Exception as exc:  # noqa: BLE001 — must not kill the server
            logger.exception("separation failed")
            self._respond(500, {"error": str(exc), "code": "SEPARATION_FAILED"})


def main() -> None:
    logger.info("%s starting (model %s@%s, device %s)", MODEL_ID, MODEL_ID, MODEL_VERSION, DEVICE)
    # Assembled and verified BEFORE the listener opens, so a missing or corrupted
    # checkpoint fails the container at start — the endpoint never reaches InService and
    # the fault is visible at deploy time. Doing it lazily on first invocation would give
    # a healthy-looking endpoint that fails every job.
    # bundleDigest is the only trust anchor. The staged canonical manifest must hash
    # to it and every file must match the manifest, or the container refuses to serve.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files against bundleDigest", len(verified))
    _build_model_repo()
    logger.info("%s listening on :%d", MODEL_ID, PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), _Handler).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
