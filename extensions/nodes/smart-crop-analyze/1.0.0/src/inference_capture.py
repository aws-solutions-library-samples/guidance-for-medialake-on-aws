"""Read Elemental Inference's smart-crop centre track from a MediaConvert job.

MediaConvert's Smart crop (``ScalingBehavior: SMART_CROP``) creates an Elemental Inference
feed for the job, sends the input to it, and deletes the feed when the job ends. It writes
only the cropped video. This module runs a small analysis job and reads the feed's
metadata WHILE the job runs, which is how the region-of-interest centres become a crop
plan someone can review and edit:

1. Submit a job with one small ``SMART_CROP`` output (the proxy is kept as a preview of
   what Inference chose).
2. Poll ``GetJob`` until ``ElementalInferenceConfiguration.Feeds[0]`` is associated, then
   ``GetFeed`` for the data endpoint and the cropping output's name.
3. Read ``POST {endpoint}/v1/feed/{id}/input/0/metadata`` in windows of at most 30 s (the
   service's limit) until the centres cover the analysed range and two reads in a row
   agree (early reads can be provisional).

Proven against a test deployment on 2026-11-10. Reading a MediaConvert-managed feed is
not documented by AWS, so every failure here is named and the caller can fall back.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

__all__ = [
    "AnalysisJobFailed",
    "CapturedTrack",
    "TrackLost",
    "build_analysis_job",
    "capture_track",
    "metadata_window",
]

#: SigV4 service name for the Elemental Inference data plane.
SIGNING_SERVICE = "elemental-inference"

#: The metadata query refuses a range longer than this (``RESULT_SET_TOO_LARGE``).
MAX_WINDOW_MS = 30_000
#: A track "covers" the range when its last centre is within this of the end.
COVERAGE_SLACK_MS = 250


class AnalysisJobFailed(RuntimeError):
    """The MediaConvert analysis job ended in ERROR or CANCELED."""


class TrackLost(RuntimeError):
    """The job finished (and its feed was deleted) before the whole track was read."""


@dataclass
class CapturedTrack:
    items: list[dict[str, Any]]
    feed_arn: str
    output_name: str
    reads: int = 0
    job_status: str = ""
    preview_uri: str = ""
    log: list[str] = field(default_factory=list)


def build_analysis_job(
    *,
    source_uri: str,
    role_arn: str,
    queue_arn: str,
    destination: str,
    clip: dict[str, str] | None,
    tags: dict[str, str],
    slow: bool = False,
) -> dict[str, Any]:
    """A CreateJob request with one small SMART_CROP output.

    ``slow`` adds a second, full-height output so the transcode outlasts inference — the
    retry used when a fast job ended before its track was read.
    """

    def output(width: int, height: int, modifier: str, bitrate: int) -> dict[str, Any]:
        return {
            "NameModifier": modifier,
            "ContainerSettings": {"Container": "MP4", "Mp4Settings": {}},
            "VideoDescription": {
                "Width": width,
                "Height": height,
                "ScalingBehavior": "SMART_CROP",
                "CodecSettings": {
                    "Codec": "H_264",
                    "H264Settings": {
                        "RateControlMode": "QVBR",
                        "QvbrSettings": {"QvbrQualityLevel": 5},
                        "MaxBitrate": bitrate,
                        "FramerateControl": "INITIALIZE_FROM_SOURCE",
                    },
                },
            },
        }

    outputs = [output(270, 480, "_smartcrop_preview", 600_000)]
    if slow:
        outputs.append(output(1080, 1920, "_smartcrop_full", 6_000_000))
    job_input: dict[str, Any] = {
        "FileInput": source_uri,
        "VideoSelector": {},
        "TimecodeSource": "ZEROBASED",
    }
    if clip:
        job_input["InputClippings"] = [clip]
    request: dict[str, Any] = {
        "Role": role_arn,
        "Settings": {
            "Inputs": [job_input],
            "OutputGroups": [
                {
                    "Name": "Smart crop analysis",
                    "OutputGroupSettings": {
                        "Type": "FILE_GROUP_SETTINGS",
                        "FileGroupSettings": {"Destination": destination},
                    },
                    "Outputs": outputs,
                }
            ],
        },
        # Smart features do not run with accelerated transcoding.
        "AccelerationSettings": {"Mode": "DISABLED"},
        "StatusUpdateInterval": "SECONDS_10",
        "Tags": tags,
        "UserMetadata": tags,
    }
    if queue_arn:
        request["Queue"] = queue_arn
    return request


def metadata_window(
    endpoint: str,
    feed_id: str,
    output_name: str,
    start_ms: int,
    end_ms: int,
    frame_rate: Fraction,
    *,
    http: Any,
    timeout: float = 10.0,
) -> list[dict[str, Any]] | None:
    """One metadata read, ``None`` when nothing is available yet (404).

    Sent through ``http`` (the node's ``ctx.http``) signed for ``elemental-inference``:
    the data-plane metadata call is not in the AWS SDK. The client retries throttling
    (HTTP 429) with backoff and raises a throttling error when it persists, which the
    middleware classifies so Step Functions retries the step; a read here never handles
    a 429 itself.
    """
    url = f"{endpoint.rstrip('/')}/v1/feed/{feed_id}/input/0/metadata"
    if not url.startswith("http"):
        url = "https://" + url
    body = {
        "outputName": output_name,
        "timeSpecification": {
            "ptsBased": {"startPts": start_ms, "endPts": end_ms, "timescale": 1000}
        },
        "parameters": {
            "smartCropping": {
                "frameRate": {
                    "numerator": frame_rate.numerator,
                    "denominator": frame_rate.denominator,
                }
            }
        },
    }
    response = http.post(url, json=body, sign=SIGNING_SERVICE, timeout=timeout)
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        detail = (getattr(response, "text", "") or "")[:300]
        raise RuntimeError(
            f"Elemental Inference metadata read failed ({response.status_code}): {detail}"
        )
    return list((response.json() or {}).get("items") or [])


def _read_all(read: Callable[[int, int], list[dict[str, Any]] | None], duration_ms: int):
    items: list[dict[str, Any]] = []
    any_data = False
    t = 0
    while t < duration_ms:
        end = min(t + MAX_WINDOW_MS, duration_ms + 1)
        got = read(t, end)
        if got is not None:
            any_data = True
            items.extend(got)
        t = end
    return items if any_data else None


def _signature(items: list[dict[str, Any]]) -> tuple:
    last = items[-1] if items else {}
    centre = (((last.get("metadata") or {}).get("smartCropping") or {}).get("crop") or {}).get(
        "centerPoint"
    ) or {}
    return (len(items), last.get("pts"), centre.get("xPosition"), centre.get("yPosition"))


def capture_track(
    *,
    mediaconvert: Any,
    inference: Any,
    job_id: str,
    duration_ms: int,
    frame_rate: Fraction,
    http: Any,
    deadline: float,
    poll_seconds: float = 1.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    read_window: Callable[..., list[dict[str, Any]] | None] = metadata_window,
) -> CapturedTrack:
    """Poll the analysis job and read its centre track until it is complete and stable.

    Raises :class:`AnalysisJobFailed`, :class:`TrackLost`, or ``TimeoutError`` when
    ``deadline`` (a ``clock()`` value) passes first.
    """
    endpoint = feed_id = output_name = feed_arn = ""
    previous: tuple | None = None
    last_covered: list[dict[str, Any]] | None = None
    reads = 0
    log: list[str] = []
    while True:
        if clock() > deadline:
            raise TimeoutError(
                f"Smart crop analysis did not finish reading the track in time ({reads} reads)"
            )
        job = mediaconvert.get_job(Id=job_id)["Job"]
        status = job.get("Status", "")
        if status in ("ERROR", "CANCELED"):
            raise AnalysisJobFailed(
                f"MediaConvert analysis job {job_id} {status}: {job.get('ErrorMessage', '')}"
            )
        feeds = (job.get("ElementalInferenceConfiguration") or {}).get("Feeds") or []
        state = feeds[0].get("FeedManagementState", "") if feeds else ""
        if feeds and not endpoint and state in ("CREATED", "ASSOCIATED"):
            feed_arn = feeds[0]["Arn"]
            feed_id = feed_arn.rsplit("/", 1)[-1]
            feed = inference.get_feed(id=feed_id)
            endpoint = (feed.get("dataEndpoints") or [""])[0]
            outputs = [
                o for o in feed.get("outputs") or [] if "cropping" in (o.get("outputConfig") or {})
            ]
            output_name = (outputs or [{}])[0].get("name", "")
            log.append(f"feed {feed_id} endpoint {endpoint} output {output_name}")
        if endpoint and output_name and state in ("CREATED", "ASSOCIATED"):

            def read(
                a: int, b: int, _e: str = endpoint, _f: str = feed_id, _o: str = output_name
            ) -> list[dict[str, Any]] | None:
                return read_window(_e, _f, _o, a, b, frame_rate, http=http)

            items = _read_all(read, duration_ms)
            reads += 1
            if items:
                last_ms = max(int(i.get("pts", 0)) for i in items)
                covered = last_ms >= duration_ms - COVERAGE_SLACK_MS - int(1000 / frame_rate)
                signature = _signature(items)
                if covered and signature == previous:
                    return CapturedTrack(
                        items=items,
                        feed_arn=feed_arn,
                        output_name=output_name,
                        reads=reads,
                        job_status=status,
                        log=log,
                    )
                previous = signature if covered else None
                if covered:
                    last_covered = items
        if status == "COMPLETE" and last_covered is not None:
            # The job finished, so inference has too: the last covering read is final.
            return CapturedTrack(
                items=last_covered,
                feed_arn=feed_arn,
                output_name=output_name,
                reads=reads,
                job_status=status,
                log=log,
            )
        if status == "COMPLETE" or state in ("PENDING_DELETION", "DELETED"):
            raise TrackLost(
                f"MediaConvert job {job_id} finished before its smart-crop track was read "
                f"({reads} reads, feed {state or 'not seen'})"
            )
        sleep(poll_seconds)
