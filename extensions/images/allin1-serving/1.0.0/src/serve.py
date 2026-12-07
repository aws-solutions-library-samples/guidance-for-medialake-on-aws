"""All-In-One song-structure server.

Same container interface as the phase-0 stub and demucs-serving (``/ping`` + ``/invocations``
on 8080) against the same ``audio.model-request.v1`` contract, so the transport, the job
lifecycle and the collect node do not change when a new model lands. What changes is what
comes out: sections with labels, BPM, beats and downbeats.

Two things in here are load-bearing and neither is obvious from allin1's API.

STEM REUSE — THE POINT OF THE WHOLE STORY
-----------------------------------------
allin1 runs HTDemucs itself before analysing, and Demucs is the dominant cost in this
pipeline. Re-separating audio that separation already separated would roughly double the
GPU bill for nothing, so reuse is a v1 requirement rather than an optimisation.

allin1's own cache is the mechanism, and its shape is exact (``allin1/demix.py``)::

    {demix_dir}/htdemucs/{input filename without extension}/{bass,drums,other,vocals}.wav

It skips separation only when ALL FOUR files are present, and it prints
``=> Found N tracks already demixed, M to demix.`` — which is the log line that proves
reuse happened. Because the skip is keyed on the INPUT FILENAME's stem, the region file
this wrapper writes and the cache directory it fills must agree; that agreement is
computed in one place (:func:`region_basename`) rather than spelled twice.

A missing or misnamed stem does not fail — it silently re-separates. So the placement is
verified after the fact (:func:`place_stems`) and the wrapper records what it staged.

WEIGHTS COME FROM THE MOUNT, NOT FROM HUGGINGFACE
-------------------------------------------------
``allin1.analyze`` calls ``load_pretrained_model(model_name=...)``, which calls
``hf_hub_download`` — there is no parameter for a local checkpoint, so an unmodified
container fetches its weights over the network at inference time and the registry's pinned
digests mean nothing. The loader is therefore replaced (:func:`_install_local_loader`)
with one that reads the eight staged, digest-verified ``harmonix-fold*.pth`` files and
assembles the same ensemble allin1 would have. That is a deliberate shim into a third-party
module, taken because the library offers no injection point, and it is narrow: it
reimplements ten lines of ``allin1/models/loaders.py`` and leaves allin1's analysis
pipeline untouched.

"""

from __future__ import annotations

import hashlib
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

import boto3

PORT = 8080
MODEL_ID = "allin1-structure"
MODEL_VERSION = os.environ.get("AUDIO_MODEL_VERSION", "1.1.0")
RESULT_SCHEMA = "music.structure-result.v1"
#: The ensemble allin1 loads by default, and therefore the one its published section/BPM
#: quality refers to. Named so a checkpoint set that does not match is a loud mismatch.
MODEL_NAME = os.environ.get("ALLIN1_MODEL", "harmonix-all")
#: allin1's HTDemucs cache root and spectrogram scratch. Under /tmp: the container
#: filesystem is read-only elsewhere.
DEMIX_DIR = pathlib.Path(os.environ.get("ALLIN1_DEMIX_DIR", "/tmp/allin1/demix"))
SPEC_DIR = pathlib.Path(os.environ.get("ALLIN1_SPEC_DIR", "/tmp/allin1/spec"))
#: Where SageMaker mounts the staged checkpoint bundle.
MODEL_DIR = pathlib.Path(os.environ.get("SM_MODEL_DIR", "/opt/ml/model"))
DEVICE = os.environ.get("ALLIN1_DEVICE", "cuda")
#: The four stems htdemucs produces, and the exact set allin1's cache check requires.
EXPECTED_STEMS = ("bass", "drums", "other", "vocals")
#: The analysis master's rate. allin1 resamples internally; this is echoed for provenance.
SAMPLE_RATE = 44100
_CHUNK = 1024 * 1024

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("allin1-serving")
s3 = boto3.client("s3")


class ContractError(ValueError):
    """The request does not satisfy audio.model-request.v1."""


class StructureError(RuntimeError):
    """allin1 ran and failed. Distinct from a contract fault so the transport's error
    taxonomy can tell a caller mistake from a model failure."""


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    if not isinstance(uri, str) or not uri.startswith("s3://") or "/" not in uri[5:]:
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

    Bounded because ffmpeg echoes its input paths, and an unbounded tail would put
    presigned URLs and bucket keys into an error surfaced to a caller.
    """
    result = subprocess.run(args, capture_output=True, text=True, check=False)  # noqa: S603
    if result.returncode != 0:
        tail = (result.stderr or "")[-800:]
        raise StructureError(f"{args[0]} exited {result.returncode}: {tail}")


def region_basename(index: int) -> str:
    """The stem-less filename used for region ``index``.

    ONE definition, used both for the cropped WAV this wrapper writes and for the demix
    cache directory the reused stems are placed in. allin1 keys its cache on the input
    file's ``Path.stem``, so if those two ever disagreed the cache would miss and Demucs
    would run again — the exact failure this story exists to prevent, and a silent one.
    """
    return f"region-{index:03d}"


def _crop(source: pathlib.Path, target: pathlib.Path, start_ms: int, end_ms: int) -> None:
    """Cut one region out of the analysis master, sample-accurately.

    Re-encoded to PCM rather than stream-copied: a copy cuts on container boundaries, and
    a structure analysis whose input is offset by tens of milliseconds from the region it
    claims produces section boundaries that are all slightly wrong.
    """
    args = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(source)]
    if start_ms:
        args += ["-ss", f"{start_ms / 1000:.3f}"]
    if end_ms:
        args += ["-to", f"{end_ms / 1000:.3f}"]
    args += ["-vn", "-acodec", "pcm_s16le", "-ar", str(SAMPLE_RATE), "-ac", "2", str(target)]
    _run(args)


def load_stems_manifest(uri: str) -> list[dict[str, Any]]:
    """Read a separation result manifest and return its regions.

    Accepts the ``audio.separation-result.v1`` document demucs-serving writes. A manifest
    that cannot be read is NOT fatal: structure analysis still works by separating for
    itself, so a broken reuse hint should degrade cost, not availability.
    """
    bucket, key = _parse_s3_uri(uri)
    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    manifest = json.loads(body)
    regions = manifest.get("regions")
    if not isinstance(regions, list):
        raise StructureError(f"stems manifest {uri} has no regions list")
    return regions


def place_stems(region_index: int, stems: dict[str, Any]) -> bool:
    """Populate allin1's demix cache for one region. True when the cache will HIT.

    Returns False rather than raising when the stem set is incomplete: allin1 would then
    separate this region itself, which is expensive but correct. The caller logs the miss
    so a layout regression shows up as a cost signal rather than as silence.
    """
    target_dir = DEMIX_DIR / "htdemucs" / region_basename(region_index)
    target_dir.mkdir(parents=True, exist_ok=True)

    placed: list[str] = []
    for name in EXPECTED_STEMS:
        entry = stems.get(name)
        uri = (entry or {}).get("uri") if isinstance(entry, dict) else None
        if not isinstance(uri, str) or not uri.startswith("s3://"):
            continue
        bucket, key = _parse_s3_uri(uri)
        destination = target_dir / f"{name}.wav"
        s3.download_file(bucket, key, str(destination))
        placed.append(name)

    # allin1 skips separation only when ALL FOUR are present. Anything less is a miss, so
    # report it as one rather than counting a partial fill as reuse.
    complete = len(placed) == len(EXPECTED_STEMS)
    logger.info(
        "region %d: placed %d/%d stems in %s (cache %s)",
        region_index,
        len(placed),
        len(EXPECTED_STEMS),
        target_dir,
        "HIT" if complete else "MISS",
    )
    return complete


def _probe_duration_ms(path: pathlib.Path) -> int | None:
    """Duration of a local audio file in milliseconds, or None if it cannot be read.

    Needed only to normalise region bounds (see :func:`stems_align`). ffprobe ships with
    the ffmpeg package the image already installs. Returns None rather than raising: a
    failed probe should cost reuse, never the analysis.

    "Cannot be read" includes ffprobe not being installed at all. An absent binary makes
    ``subprocess.run`` raise ``FileNotFoundError`` rather than return non-zero, so
    catching only the non-zero case left this function able to raise — the one thing its
    contract promises it will not do. That is not hypothetical: it is why three tests in
    this suite fail on a CI image without ffmpeg while passing on any developer machine
    that has it, and it would equally have turned a stripped runtime image into failed
    analyses instead of un-normalised bounds.
    """
    try:
        result = subprocess.run(  # noqa: S603
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:  # FileNotFoundError (absent) and PermissionError (unexecutable)
        logger.warning("ffprobe is unavailable (%s); skipping the duration probe", exc)
        return None
    if result.returncode != 0:
        logger.warning("ffprobe could not read a duration from %s", path.name)
        return None
    try:
        return int(round(float(result.stdout.strip()) * 1000))
    except ValueError:
        logger.warning("ffprobe returned an unparseable duration: %r", result.stdout[:80])
        return None


#: How far from the probed duration an end bound may sit and still mean "the end".
#:
#: NOT a fudge factor — the two encodings of a whole-file region are written by two
#: different tools measuring two different things, and they do not agree to the
#: millisecond. Observed in a dev environment: ffprobe reports the decoded WAV at 120011 ms while
#: the manifest carries 120050 ms from the upstream media_info probe of the lossy
#: original — 39 ms apart, so an exact comparison refused reuse and re-ran HTDemucs.
#:
#: The gap is bounded by how the disagreement arises: a container header's duration
#: versus a decoded sample count differ by the codec's frame size plus encoder
#: delay/padding — ~26 ms per MP3 frame, ~23 ms per AAC frame, ~25 ms of encoder delay.
#: A hundred milliseconds is a generous ceiling on that; 250 ms is 2.5x it.
#:
#: The upper bound is musical: this must stay under one beat (250 ms is a beat at 240
#: BPM) so that a region deliberately trimmed short of the file end can never be
#: mistaken for the whole file by enough audio to move a downbeat.
WHOLE_FILE_TOLERANCE_MS = 250


def _region_end_ms(region: dict[str, Any], duration_ms: int | None) -> int:
    """A region's end bound, with every encoding of "the end of the file" resolved to one.

    ``endMs == 0`` (or absent) means "to the end of the file" — that is what ``_crop``
    implements by omitting ffmpeg's ``-to``. So a whole-file region can arrive as
    ``{0, 0}`` OR as ``{0, <duration>}``, and both describe the same audio.

    AND ``<duration>`` IS NOT ONE NUMBER. Whoever wrote the manifest measured the file
    with their own tool, which is why the near-duration case is folded in too rather than
    only the literal zero — see :data:`WHOLE_FILE_TOLERANCE_MS`. Both forms collapse onto
    the locally probed duration, so two regions that each mean "the end" compare equal
    however each one said it.
    """
    end_ms = int(region.get("endMs") or 0)
    if duration_ms is None:
        return end_ms
    if end_ms == 0 or abs(end_ms - duration_ms) <= WHOLE_FILE_TOLERANCE_MS:
        return duration_ms
    return end_ms


def stems_align(
    requested: dict[str, Any],
    separated: dict[str, Any],
    duration_ms: int | None = None,
) -> bool:
    """Whether a separation region describes the SAME span as the requested region.

    Reuse pairs the two lists by index, which is right when both come from the same
    detector — that is how the pipeline wires it. It is catastrophically wrong otherwise,
    and silently so: feeding the stems of a whole 120-second master into the demix cache of
    a 30-second crop makes allin1 analyse four stems that do not correspond to the audio it
    was handed. It returns sections and a BPM, they look entirely plausible, and they
    describe different music.

    So the bounds are compared rather than trusted. A mismatch is downgraded to a MISS —
    allin1 separates that region for itself, which costs GPU minutes and is correct —
    rather than raised, because a caller passing its own region set is not an error.

    THE WHOLE-FILE CASE HAS TWO ENCODINGS AND BOTH MUST COMPARE EQUAL.

    ``endMs == 0`` means "to the end", so the whole file is ``{0, 0}`` — and a caller that
    knows the duration may just as reasonably send ``{0, 120050}``. Comparing the raw
    integers makes those two unequal, which would refuse reuse for the single most common
    request shape in the pipeline today (no music detector yet, so every asset IS one
    whole-file region) and silently double its cost. ``duration_ms`` resolves the
    open-ended form on both sides before comparing; without it the comparison falls back
    to raw bounds, which is still correct for two identically-encoded regions.

    The resolution is deliberately approximate at the file end — the two sides measured the
    duration with different tools and disagree by tens of milliseconds. See
    :data:`WHOLE_FILE_TOLERANCE_MS`, which is what makes the real manifest reuse rather
    than re-separate.
    """
    if int(requested.get("startMs") or 0) != int(separated.get("startMs") or 0):
        return False
    return _region_end_ms(requested, duration_ms) == _region_end_ms(separated, duration_ms)


def _install_local_loader() -> None:
    """Point allin1's model loader at the staged checkpoints instead of HuggingFace.

    ``allin1/analyze.py`` does ``from .models import load_pretrained_model``, so the name
    that ``analyze()`` actually calls is a module global on ``allin1.analyze`` — replacing
    that attribute is what takes effect.

    IT MUST BE LOOKED UP VIA ``sys.modules``, NOT AS ``allin1.analyze``.

    ``allin1/__init__.py`` does ``from .analyze import analyze``, which binds the FUNCTION
    to the name ``analyze`` in the package namespace, shadowing the submodule of the same
    name. So ``from allin1 import analyze`` hands back the function, and assigning
    ``analyze.load_pretrained_model = ...`` sets an attribute on a function object where
    nothing will ever read it. That is exactly what the first version of this did: the
    patch appeared to succeed, and every invocation still reached HuggingFace —

        File ".../allin1/analyze.py", line 124, in analyze
            model = load_pretrained_model(
        File ".../allin1/models/loaders.py", line 53, in load_pretrained_model
            checkpoint_path = hf_hub_download(repo_id='taejunkim/allinone', ...)
        huggingface_hub.errors.OfflineModeIsEnabled

    ``sys.modules['allin1.analyze']`` is always the module, whatever the package namespace
    has been rebound to.

    The replacement mirrors ``allin1/models/loaders.py`` exactly — ``torch.load`` →
    ``AllInOne(config)`` → ``load_state_dict`` → ``Ensemble`` — and differs only in where
    the bytes come from.
    """
    import torch
    from allin1.models.allinone import AllInOne
    from allin1.models.ensemble import Ensemble
    from allin1.models.loaders import ENSEMBLE_MODELS, NAME_TO_FILE
    from omegaconf import OmegaConf

    analyze_module = sys.modules.get("allin1.analyze")
    if analyze_module is None:  # pragma: no cover — allin1 is imported by the caller
        import allin1  # noqa: F401  -- populates sys.modules['allin1.analyze']

        analyze_module = sys.modules["allin1.analyze"]

    def _load_one(model_name: str, device: str) -> Any:
        filename = NAME_TO_FILE.get(model_name)
        if filename is None:
            raise StructureError(
                f"unknown allin1 model {model_name!r}; expected one of {sorted(NAME_TO_FILE)}"
            )
        path = MODEL_DIR / filename
        if not path.is_file():
            raise StructureError(
                f"staged checkpoint {path} is missing. The registry pins the eight "
                f"harmonix folds; the model data mount does not carry {filename}, and "
                f"this container will not download it."
            )
        checkpoint = torch.load(path, map_location=device)
        config = OmegaConf.create(checkpoint["config"])
        model = AllInOne(config).to(device)
        model.load_state_dict(checkpoint["state_dict"])
        model.eval()
        return model

    def local_loader(
        model_name: str | None = None,
        cache_dir: Any = None,  # noqa: ARG001 — signature parity with the real loader
        device: Any = None,
    ) -> Any:
        device = str(device or DEVICE)
        if model_name in ENSEMBLE_MODELS:
            members = [_load_one(name, device) for name in ENSEMBLE_MODELS[model_name]]
            logger.info(
                "loaded %s from %s (%d folds, offline)", model_name, MODEL_DIR, len(members)
            )
            ensemble = Ensemble(members).to(device)
            ensemble.eval()
            return ensemble
        model = _load_one(model_name or next(iter(NAME_TO_FILE)), device)
        logger.info("loaded %s from %s (single fold, offline)", model_name, MODEL_DIR)
        return model

    analyze_module.load_pretrained_model = local_loader


def _staged_artifacts() -> list[tuple[pathlib.Path, str]]:
    """``(staged file, expected sha256)`` for every staged weight file.

    Two mount layouts exist. The runtime model staging (installations from AI Models >
    Self-hosted) writes the weights beside a canonical ``_bundle.json`` that
    :func:`model_bundle.verify_from_env` has already checked against ``bundleDigest``. The
    CDK-staged mount of AudioModelsStack wrote ``provenance.json`` instead. Reading only
    ``provenance.json`` made every runtime installation fail at start and never become
    ready.
    """
    provenance_path = MODEL_DIR / "provenance.json"
    if provenance_path.is_file():
        artifacts = (json.loads(provenance_path.read_text()).get("artifacts")) or []
        if not artifacts:
            raise StructureError(f"{provenance_path} declares no artifacts")
        return [
            (MODEL_DIR / str(a.get("filename") or ""), str(a.get("sha256") or ""))
            for a in artifacts
        ]
    bundle_path = MODEL_DIR / "_bundle.json"
    if not bundle_path.is_file():
        raise StructureError(
            f"no _bundle.json or provenance.json under {MODEL_DIR}: the model data mount is "
            "missing or was not staged, so there are no verifiable weights to load"
        )
    files = json.loads(bundle_path.read_text()).get("files") or []
    if not files:
        raise StructureError(f"{bundle_path} lists no files")
    return [(MODEL_DIR / str(f.get("path") or ""), str(f.get("sha256") or "")) for f in files]


def verify_staged_checkpoints() -> int:
    """Verify the staged weights against their manifest. Returns the file count.

    Runs at container START so a corrupted or partial mount fails before the endpoint
    reaches InService, rather than at the first job. The checkpoints are ~1.4 MB each, so
    hashing all eight costs nothing.
    """
    artifacts = _staged_artifacts()
    for staged, expected in artifacts:
        if not staged.is_file():
            raise StructureError(f"staged artifact {staged} is missing from the mount")
        actual = _sha256_of(staged)
        if expected and actual != expected:
            raise StructureError(
                f"{staged.name} does not match its pinned digest: expected {expected}, "
                f"got {actual}. Refusing to analyse with an unverified checkpoint."
            )
    logger.info("verified %d staged checkpoint(s) in %s", len(artifacts), MODEL_DIR)
    return len(artifacts)


def _analyze_region(path: pathlib.Path) -> Any:
    """Run allin1 over one cropped region and return its AnalysisResult."""
    import allin1

    results = allin1.analyze(
        paths=[path],
        model=MODEL_NAME,
        device=DEVICE,
        demix_dir=DEMIX_DIR,
        spec_dir=SPEC_DIR,
        # Byproducts are the reused stems and the spectrogram. Kept so a run's evidence
        # (which stems were actually present) survives for the duration of the job;
        # everything is under /tmp and dies with the container anyway.
        keep_byproducts=True,
        # No out_dir: allin1 uses it as a "already analysed" cache keyed on filename, and
        # region-000 of one asset is not region-000 of the next. Results are returned in
        # memory and written by this wrapper.
        multiprocess=False,
    )
    if not results:
        raise StructureError(f"allin1 returned no result for {path.name}")
    return results[0] if isinstance(results, list) else results


def _structure_from_result(result: Any, start_ms: int) -> dict[str, Any]:
    """Convert one AnalysisResult into the result schema, rebased to asset time.

    allin1 reports everything in seconds relative to the CROPPED region. The region's own
    offset is added here so every downstream consumer — timeline lanes, search facets,
    lyric alignment — reads asset time. Without this a multi-song asset would place every
    section boundary at the wrong point, and it would look plausible.
    """
    offset_s = start_ms / 1000.0

    sections = [
        {
            "startMs": int(round((float(segment.start) + offset_s) * 1000)),
            "endMs": int(round((float(segment.end) + offset_s) * 1000)),
            "label": str(segment.label),
        }
        for segment in (getattr(result, "segments", None) or [])
    ]
    beats = [round(float(t) + offset_s, 3) for t in (getattr(result, "beats", None) or [])]
    downbeats = [round(float(t) + offset_s, 3) for t in (getattr(result, "downbeats", None) or [])]

    bpm = getattr(result, "bpm", None)
    return {
        "bpm": int(bpm) if isinstance(bpm, (int, float)) else None,
        "sections": sections,
        "beats": beats,
        "downbeats": downbeats,
        "beatPositions": [int(p) for p in (getattr(result, "beat_positions", None) or [])],
    }


def handle_invocation(body: bytes) -> dict[str, Any]:
    """Analyse the requested audio and write result.json. Returns the acknowledgement."""
    try:
        request = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ContractError(f"request body is not JSON: {exc}") from exc
    if not isinstance(request, dict):
        raise ContractError("request body must be a JSON object")

    job_id = str(request.get("jobId") or "")
    request_input = request.get("input") or {}
    audio_uri = str(request_input.get("audioUri") or "")
    if not audio_uri:
        raise ContractError("request.input.audioUri (s3:// URI) is required")
    output = request.get("output") or {}
    result_prefix = str(output.get("resultPrefix") or "")
    if not result_prefix:
        raise ContractError("request.output.resultPrefix (s3:// URI) is required")

    regions = request_input.get("regions")
    if regions is not None and not isinstance(regions, list):
        raise ContractError("request.input.regions must be a list when present")
    if not regions:
        regions = [{"startMs": 0, "endMs": 0}]

    stems_manifest_uri = request_input.get("stemsManifestUri")
    if stems_manifest_uri is not None and not isinstance(stems_manifest_uri, str):
        raise ContractError("request.input.stemsManifestUri must be a string when present")

    out_bucket, out_prefix = _parse_s3_uri(result_prefix.rstrip("/"))
    src_bucket, src_key = _parse_s3_uri(audio_uri)

    # Reuse hints are read BEFORE any analysis so a broken manifest is one log line rather
    # than a failure midway through a paid GPU run.
    stem_regions: list[dict[str, Any]] = []
    if stems_manifest_uri:
        try:
            stem_regions = load_stems_manifest(stems_manifest_uri)
        except Exception as exc:  # noqa: BLE001 — reuse is an optimisation, not a contract
            logger.warning(
                "could not read stems manifest %s (%s); allin1 will separate for itself",
                stems_manifest_uri,
                exc,
            )

    logger.info(
        "job %s: %d region(s) from %s (stem reuse: %s)",
        job_id,
        len(regions),
        audio_uri,
        f"{len(stem_regions)} region(s) offered" if stem_regions else "none",
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = pathlib.Path(tmp)
        master = tmpdir / "master.wav"
        s3.download_file(src_bucket, src_key, str(master))
        # Probed once, not per region: it only exists to resolve the open-ended endMs=0
        # encoding so a whole-file request and a whole-file separation compare equal.
        duration_ms = _probe_duration_ms(master) if stem_regions else None
        logger.info(
            "downloaded %d bytes (duration %s ms)",
            master.stat().st_size,
            duration_ms if duration_ms is not None else "unknown",
        )

        manifest_regions: list[dict[str, Any]] = []
        reused_regions = 0
        for index, entry in enumerate(regions):
            start_ms = int(entry.get("startMs") or 0)
            end_ms = int(entry.get("endMs") or 0)
            logger.info("region %d: %d-%d ms", index, start_ms, end_ms)

            # The cropped file's stem IS the demix cache key, so both come from
            # region_basename and cannot drift apart.
            cropped = tmpdir / f"{region_basename(index)}.wav"
            if start_ms or end_ms:
                _crop(master, cropped, start_ms, end_ms)
            else:
                # Whole-file region. Hard-linked rather than copied: both paths are in the
                # same temporary directory, and a two-hour analysis master is over a
                # gigabyte — reading it into memory to write it back out would be the
                # container's peak memory for no reason. The link exists only to give the
                # file the name the demix cache is keyed on.
                try:
                    os.link(master, cropped)
                except OSError:
                    shutil.copyfile(master, cropped)

            cache_hit = False
            if index < len(stem_regions):
                separated = stem_regions[index] or {}
                stems = separated.get("stems")
                if not isinstance(stems, dict):
                    pass
                elif not stems_align(entry, separated, duration_ms):
                    # Same index, different span. Reusing here would analyse stems that do
                    # not correspond to this audio and return a plausible wrong answer.
                    logger.warning(
                        "region %d requested %d-%d ms but the stems manifest's region %d "
                        "covers %d-%d ms — refusing to reuse mismatched stems; allin1 will "
                        "separate this region itself",
                        index,
                        start_ms,
                        end_ms,
                        index,
                        int(separated.get("startMs") or 0),
                        int(separated.get("endMs") or 0),
                    )
                else:
                    cache_hit = place_stems(index, stems)
            if cache_hit:
                reused_regions += 1
            else:
                logger.warning(
                    "region %d has no reusable stem set — allin1 will run HTDemucs for it",
                    index,
                )

            result = _analyze_region(cropped)
            region_structure = _structure_from_result(result, start_ms)
            region_structure["startMs"] = start_ms
            region_structure["endMs"] = end_ms
            manifest_regions.append(region_structure)
            logger.info(
                "region %d: bpm=%s sections=%d beats=%d",
                index,
                region_structure["bpm"],
                len(region_structure["sections"]),
                len(region_structure["beats"]),
            )

    manifest = {
        "schema": RESULT_SCHEMA,
        "model": MODEL_ID,
        "sampleRate": SAMPLE_RATE,
        "provenance": {
            "modelId": MODEL_ID,
            "modelVersion": MODEL_VERSION,
            "ensemble": MODEL_NAME,
            # Recorded in the RESULT, not just the log: whether separation was reused is a
            # cost fact about this job, and the collect node surfaces it.
            "stemsReused": reused_regions,
            "regionsAnalyzed": len(manifest_regions),
        },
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
    logger.info(
        "wrote %s (reused stems for %d/%d regions)",
        result_uri,
        reused_regions,
        len(manifest_regions),
    )

    return {
        "schema": "audio.model-ack.v1",
        "resultUri": result_uri,
        "summary": {
            "regionsProcessed": len(manifest_regions),
            "stemsReused": reused_regions,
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
            logger.warning("contract error: %s", exc)
            self._respond(422, {"error": str(exc), "code": "CONTRACT_ERROR"})
        except Exception as exc:  # noqa: BLE001 — must not kill the server
            logger.exception("structure analysis failed")
            self._respond(500, {"error": str(exc), "code": "STRUCTURE_FAILED"})


def main() -> None:
    logger.info(
        "%s starting (model %s@%s, ensemble %s, device %s)",
        MODEL_ID,
        MODEL_ID,
        MODEL_VERSION,
        MODEL_NAME,
        DEVICE,
    )
    # Verified and rewired BEFORE the listener opens: a bad mount should fail the container
    # at start, so the endpoint never reaches InService with weights it cannot load.
    # bundleDigest is the only trust anchor. The staged canonical manifest must hash
    # to it and every file must match the manifest, or the container refuses to serve.
    import model_bundle  # noqa: PLC0415 - copied beside this file by the Dockerfile

    verified = model_bundle.verify_from_env(MODEL_DIR)
    logger.info("bundle verified: %d files against bundleDigest", len(verified))
    verify_staged_checkpoints()
    _install_local_loader()
    DEMIX_DIR.mkdir(parents=True, exist_ok=True)
    SPEC_DIR.mkdir(parents=True, exist_ok=True)
    logger.info("%s listening on :%d", MODEL_ID, PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), _Handler).serve_forever()  # noqa: S104


if __name__ == "__main__":
    main()
