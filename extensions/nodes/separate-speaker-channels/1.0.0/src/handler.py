"""separate-speaker-channels node handler (1.0.0).

Writes one audio file per diarized speaker — the same duration as the source, carrying
that speaker's audio where they speak and silence everywhere else — plus a manifest. This
is m2cv6's ``Separate speaker channels`` state, the last one in its speech-diarization
workflow that this port had no equivalent for.

WHAT IT IS FOR

A per-speaker channel is what makes a diarization result usable rather than merely
readable: an editor can solo one voice, a QA reviewer can listen to exactly what was
attributed to SPEAKER_01 and hear immediately whether the attribution is right, and a
downstream model can be fed one voice without the other. None of that is possible from a
transcript with labels.

WHY ALIGNED AND NOT CONCATENATED

Every output is the source's own length, so one clock serves the original audio, the
transcript, the WebVTT and these files. Concatenating a speaker's clips would be smaller
and would invalidate every timecode already published about the asset. See `channels.py`.

WHY IT READS `cluster-speakers` AND NOT THE TRANSCRIPT

It needs times and labels, which is exactly what `cluster-speakers` emits, and it needs no
text at all. Reading the assembled transcript instead would make this node depend on the
document-building step for data that exists one step earlier, and would put it downstream
of a node it has no reason to wait for — the two can run in parallel.

WHAT IT DELIBERATELY DOES NOT DO

Attribute an unlabelled sentence. A sentence whose cluster was dissolved has no known
speaker; it stays in the transcript and appears in no channel. Putting it in one channel
would attribute a voice to someone who may not have spoken it, and putting it in all of
them would do that repeatedly.

"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import time
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

_layer_path = os.path.join(
    os.path.dirname(__file__),
    *([".."] * 5),
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from channels import (  # noqa: E402
    CHANNEL_MODE_ALIGNED,
    CHANNEL_MODE_COMPACT,
    CHANNEL_MODES,
    DEFAULT_COMPACT_GAP_SEC,
    DEFAULT_FADE_MS,
    DEFAULT_MERGE_GAP_SEC,
    SpeakerChannelError,
    group_segments,
    merge_segments,
    write_speaker_channel,
    write_speaker_channel_compact,
)
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeContractError,
    NodeInput,
    NodeOutput,
    node_handler,
)
from node_middleware.artifact_io import read_artifact  # noqa: E402

__all__ = ["MANIFEST_NAME", "handler", "resolve_audio_uri", "resolve_utterances"]

log = logging.getLogger(__name__)

#: The side-car's name, matching m2cv6's.
MANIFEST_NAME = "speaker_manifest.json"

#: There is deliberately NO ceiling on speakers.
#:
#: A cap lived here, at 12, on the theory that a count that high is a clustering fault
#: rather than a programme with that many voices. Theatrical content disproved the theory:
#: two a studio episodes diarized to 18 and 19 speakers, and their own authored
#: caption files carry 14 and 18 distinct speaker labels — and a caption author labels a
#: voice only when it is ambiguous on screen, so the real cast is at or above that. The cap
#: was calibrated on interviews and podcasts, where a dozen voices genuinely is suspicious.
#:
#: Worse, it failed the whole execution over an output the transcript does not depend on:
#: `build-diarization-output` has already written a complete transcript by the time this
#: node runs, so a refusal here discarded good work for a drama with an ordinary cast.
#:
#: What the cap was really standing in for is a THROUGHPUT limit — aligned mode streams every
#: block of the source once per speaker, so cost is source-length x speaker-count against a
#: fixed Lambda timeout. That is a real constraint, but it is not a speaker count, and it is
#: measured rather than guessed: 19 channels of a 3070 s / 562 MB source took 286.8 s of the
#: 900 s budget, peaking at 1316 MB. It scales linearly in both terms, so the frontier is near
#: 25 speakers for a two-hour asset and 17 for a three-hour one. `compact` mode is the lever
#: for that case — its cost follows SPEECH rather than duration.


def _resolve(data: dict[str, Any], path: str) -> Any:
    cursor: Any = data
    for part in path.split("."):
        if not isinstance(cursor, dict) or part not in cursor:
            return None
        cursor = cursor[part]
    return cursor


def resolve_audio_uri(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The WAV to split, config first.

    Config first because the pipeline author knows which derivative is wanted, and the
    choice is a real one: the full-quality `normalized` output preserves the source's rate
    and channels, while the 16 kHz mono ASR derivative is smaller and lower fidelity. A
    speaker channel is for listening, so the template points at the former.
    """
    configured = str(config.get("audioUri") or "").strip()
    if configured:
        return configured
    for key in ("audio_uri", "audioUri"):
        candidate = data.get(key)
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


def resolve_utterances(ctx: NodeContext, config: dict[str, Any], data: dict[str, Any]) -> Any:
    """Labelled rows, from an artifact reference if one is configured, else a path."""
    artifact = config.get("utterancesArtifact")
    if isinstance(artifact, str) and "{{" in artifact:
        raise NodeContractError(
            f"the 'utterancesArtifact' reference {artifact!r} did not resolve — the "
            "referenced upstream output was not present. Falling back to the path would "
            "report 'no labelled speakers' and blame the clustering step."
        )
    if isinstance(artifact, dict):
        return list(read_artifact(ctx.s3.client, artifact))
    configured = config.get("utterancesRef")
    if isinstance(configured, str) and "{{" in configured:
        raise NodeContractError(
            f"the 'utterancesRef' reference {configured!r} did not resolve — the "
            "referenced upstream output was not present."
        )
    if isinstance(configured, list):
        return configured
    return _resolve(data, str(config.get("utterancesPath") or "utterances"))


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = ctx.config
    data = dict(inputs.data) if isinstance(inputs.data, dict) else {}

    channel_mode = str(config.get("channelMode") or CHANNEL_MODE_ALIGNED).strip().lower()
    if channel_mode not in CHANNEL_MODES:
        raise NodeContractError(
            f"channelMode {channel_mode!r} is not a mode; m2cv6 defines "
            f"{list(CHANNEL_MODES)}. {CHANNEL_MODE_ALIGNED!r} keeps the asset's own clock, "
            f"so one timeline serves the audio, the transcript and the VTT. "
            f"{CHANNEL_MODE_COMPACT!r} drops the silence and is therefore on its OWN clock "
            "— it publishes a time_map per speaker, which is the only way back to asset "
            "time. An unknown value is refused rather than defaulted, because defaulting "
            "would silently publish the wrong timeline."
        )

    audio_uri = resolve_audio_uri(config, data)
    if not audio_uri.startswith("s3://"):
        raise NodeContractError(
            "no s3:// audio URI to separate — set audioUri, or point it at "
            f"audio-normalize's full-quality output (resolved {audio_uri!r})"
        )

    try:
        by_speaker = group_segments(resolve_utterances(ctx, config, data))
    except SpeakerChannelError as exc:
        raise NodeContractError(str(exc)) from exc

    if not by_speaker:
        # Not a failure. Every sentence unlabelled means clustering dissolved every
        # cluster, which is a legitimate outcome on audio with one unclear voice, and the
        # transcript is unaffected.
        log.info(
            "SPEAKER_CHANNELS_NOTHING_TO_SEPARATE",
            extra={
                "journal_event": "SPEAKER_CHANNELS_NOTHING_TO_SEPARATE",
                "audio_uri": audio_uri,
                "correlation_id": ctx.correlation_id,
            },
        )
        return NodeOutput(data=_empty_output(audio_uri, channel_mode))

    merge_gap_sec = float(config.get("mergeGapSeconds", DEFAULT_MERGE_GAP_SEC))
    fade_ms = float(config.get("fadeMs", DEFAULT_FADE_MS))
    # Read in both modes so a mis-set value is refused whichever mode runs, rather than
    # lying dormant until someone switches to compact.
    compact_gap_sec = float(config.get("compactGapSeconds", DEFAULT_COMPACT_GAP_SEC))
    if compact_gap_sec < 0:
        raise NodeContractError(
            f"compactGapSeconds {compact_gap_sec} is negative — it is inserted silence"
        )

    speakers: dict[str, Any] = {}
    sample_rate = 0
    source_duration_sec = 0.0
    # Per-channel wall clock. With no speaker cap, the only remaining limit on this node is
    # its own timeout, and that limit is a function of source length x speaker count.
    #
    # These land on the SPEAKER_CHANNELS_SEPARATED journal event, which Lambda's default root
    # log level (WARNING) currently suppresses for every node in this repo — the middleware
    # configures no logging, so `log.info` reaches nothing. They are published anyway because
    # they cost nothing and become visible the moment that is fixed. The number that IS always
    # available is the runtime's own REPORT line, and the measured figure it gave for a
    # 19-speaker, 3070 s asset is recorded in the parity doc: 286.8 s of a 900 s budget.
    channel_seconds: list[float] = []
    with tempfile.TemporaryDirectory() as workdir:
        source_path = os.path.join(workdir, "source.wav")
        bucket, key = _parse_s3_uri(audio_uri)
        ctx.s3.client.download_file(bucket, key, source_path)

        for speaker_id in sorted(by_speaker):
            channel_started = time.monotonic()
            sentences = by_speaker[speaker_id]
            merged = merge_segments(sentences, merge_gap_sec=merge_gap_sec)
            dest_path = os.path.join(workdir, f"{speaker_id}.wav")
            time_map: list[Any] = []
            try:
                if channel_mode == CHANNEL_MODE_COMPACT:
                    stats, entries = write_speaker_channel_compact(
                        source_path,
                        dest_path,
                        merged,
                        fade_ms=fade_ms,
                        gap_sec=compact_gap_sec,
                    )
                    time_map = [entry.to_payload() for entry in entries]
                else:
                    stats = write_speaker_channel(source_path, dest_path, merged, fade_ms=fade_ms)
            except SpeakerChannelError as exc:
                raise NodeContractError(str(exc)) from exc

            uri = ctx.s3.node_artifact_uri(ctx.instance_id, f"speakers/{speaker_id}.wav")
            out_bucket, out_key = _parse_s3_uri(uri)
            ctx.s3.client.upload_file(
                dest_path,
                out_bucket,
                out_key,
                ExtraArgs={"ContentType": "audio/wav"},
            )
            # Deleted as soon as it is uploaded, so /tmp holds the source plus ONE channel
            # rather than the source plus all of them. That is what keeps the ceiling a
            # function of the asset's length instead of the speaker count.
            os.unlink(dest_path)

            speakers[speaker_id] = {
                "wav_key": out_key,
                "num_sentences": len(sentences),
                "num_segments": stats.num_segments,
                "total_speech_sec": stats.total_speech_sec,
            }
            if channel_mode == CHANNEL_MODE_COMPACT:
                # Only in compact mode, and always in it. In aligned mode the map would be
                # the identity and publishing one would imply a translation is needed.
                speakers[speaker_id]["time_map"] = time_map
                speakers[speaker_id]["compact_duration_sec"] = (
                    time_map[-1]["compact_end"] if time_map else 0.0
                )
            # Same source for every speaker, so these are the same each time round; taken
            # from the writer rather than probed separately so the manifest cannot describe
            # a geometry the files do not have.
            sample_rate = stats.sample_rate
            source_duration_sec = stats.source_duration_sec
            channel_seconds.append(time.monotonic() - channel_started)

    manifest = {
        "channel_mode": channel_mode,
        "source_audio_uri": audio_uri,
        "sample_rate": sample_rate,
        "source_duration_sec": source_duration_sec,
        "num_speakers": len(speakers),
        "merge_gap_sec": merge_gap_sec,
        "fade_ms": fade_ms,
        "speakers": speakers,
    }
    if channel_mode == CHANNEL_MODE_COMPACT:
        manifest["compact_gap_sec"] = compact_gap_sec
    manifest_uri = ctx.s3.node_artifact_uri(ctx.instance_id, f"speakers/{MANIFEST_NAME}")
    ctx.s3.put_json(manifest_uri, manifest)
    manifest_bucket, manifest_key = _parse_s3_uri(manifest_uri)

    log.info(
        "SPEAKER_CHANNELS_SEPARATED",
        extra={
            "journal_event": "SPEAKER_CHANNELS_SEPARATED",
            "audio_uri": audio_uri,
            "num_speakers": len(speakers),
            "manifest_key": manifest_key,
            "correlation_id": ctx.correlation_id,
            # The throughput facts, published because the speaker cap is gone and this is
            # what replaced it as the real limit. `channel_seconds_max` x a future speaker
            # count is the projection an operator needs, and it is only knowable from a run.
            "channel_seconds_total": round(sum(channel_seconds), 2),
            "channel_seconds_max": round(max(channel_seconds), 2) if channel_seconds else 0.0,
            "source_duration_sec": round(source_duration_sec, 2),
        },
    )
    return NodeOutput(
        data={
            "channel_mode": channel_mode,
            "num_speakers": len(speakers),
            "output_bucket": manifest_bucket,
            "speaker_manifest_key": manifest_key,
            # Keyed by speaker so a consumer can address one channel without scanning a
            # list, which is how every reader of this actually uses it.
            "speakers": speakers,
            "source_audio_uri": audio_uri,
            "skipped_reason": "",
        }
    )


def _empty_output(audio_uri: str, channel_mode: str) -> dict[str, Any]:
    """The nothing-to-separate answer, carrying every key the success path carries.

    Total on purpose: a consumer reading a key that exists only on the success path would
    get a KeyError exclusively on the empty path, which is the hardest kind of bug to
    notice.
    """
    return {
        "channel_mode": channel_mode,
        "num_speakers": 0,
        "output_bucket": "",
        "speaker_manifest_key": "",
        "speakers": {},
        "source_audio_uri": audio_uri,
        "skipped_reason": "no labelled speakers — every sentence was unattributed",
    }


def _parse_s3_uri(uri: str) -> tuple[str, str]:
    rest = uri[len("s3://") :] if uri.startswith("s3://") else uri
    bucket, _, key = rest.partition("/")
    if not bucket or not key:
        raise NodeContractError(f"{uri!r} is not an s3://bucket/key URI")
    return bucket, key
