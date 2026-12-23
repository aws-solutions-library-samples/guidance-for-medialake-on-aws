"""Models Service client for node handlers (``ctx.models``).

Lets a node invoke the Models Service over the shared API Gateway instead of
calling a provider SDK directly. A node references a model with a *tagged*
reference and the client maps it to the service's unified ``model`` field:

* ``{"kind": "alias", "aliasId": "default-video"}`` → ``{"aliasId": "..."}``
* ``{"kind": "providerModel", "providerId": "bedrock",
   "providerModelId": "amazon.nova-canvas-v1:0", "region": "us-east-1"}``
  → ``{"providerId": ..., "providerModelId": ..., "region": ...}``
* a bare string (``"default-video"`` or ``"bedrock/amazon.nova-canvas-v1:0"``)
  is forwarded as-is.

Requests are signed with SigV4 (``execute-api``) using the Lambda execution
role and carry ``X-Tenant-Id`` + ``X-Correlation-Id`` so the Models Service
applies tenant policy and cost tracking uniformly (alias or direct).

``boto3``/``botocore`` and ``requests`` are imported lazily so the layer
bundle stays light and unit tests can inject a transport/credentials.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

from medialake_node_core import call_recorder
from medialake_node_core.correlation import CORRELATION_HEADER
from medialake_node_core.http_client import (
    PIPELINE_NODE_SERVICE_ID,
    SOURCE_SERVICE_HEADER,
    caller_proof_headers,
)

#: Header the Models Service reads to de-duplicate a resubmitted job.
IDEMPOTENCY_HEADER = "Idempotency-Key"

#: Error code of the Models Service's per-run generation cap (429).
RUN_GENERATION_LIMIT = "RUN_GENERATION_LIMIT"

#: Vision route limits (``VisionRequestSchema``), mirrored so a bad call fails before a round trip.
VISION_MAX_IMAGES = 8

__all__ = ["GenerationLimitReached", "ModelInvocationError", "ModelsClient"]


class ModelInvocationError(RuntimeError):
    """Raised when a Models Service call fails or is misconfigured."""

    def __init__(
        self, message: str, *, code: str | None = None, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class GenerationLimitReached(ModelInvocationError):  # noqa: N818 - reads as a status, named by the plan
    """429 ``RUN_GENERATION_LIMIT``: this run has used its ``pipelines.maxGenerationsPerRun``.

    No job was written. A subclass of :class:`ModelInvocationError`, so a generic handler
    still catches it; a generation node catches it first to report the cap. ``limit`` and
    ``used`` come from the 429 body's ``error.details``; ``None`` when it sends none.
    """

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        limit: int | None = None,
        used: int | None = None,
    ) -> None:
        super().__init__(message, code=code, status_code=status_code)
        self.limit = limit
        self.used = used


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class ModelsClient:
    """Client for the Models Service, exposed to handlers as ``ctx.models``.

    Args:
        base_url: Models Service API base (e.g. the shared API Gateway invoke
            URL). Empty string disables the client until configured.
        tenant_id: Tenant id, sent as ``X-Tenant-Id``.
        correlation_id: Correlation id, sent as ``X-Correlation-Id``.
        region: AWS region for SigV4; defaults to ``$AWS_REGION``.
        timeout: Per-request timeout (seconds).
        credentials_provider: Optional callable returning botocore credentials
            (injectable for tests). Defaults to the boto3 session credentials.
        request_fn: Optional ``(method, url, *, data, headers, timeout) -> resp``
            callable (injectable for tests). Defaults to ``requests.request``.
        caller_context: This node's own entity ids (``pipeline_id``, ``node_id``,
            ``execution_id``). Attached to every request so the Models Service can
            record WHICH node caused an invocation, not merely that a node did.
            ``X-Source-Service: pipeline-node`` alone is a flat label — it cannot
            distinguish one node from another, so per-node and per-pipeline spend
            were unattributable. Set once here and every verb inherits it.
            ``instance_id`` and ``chunk_index`` may ride here too: they key the
            idempotency header (see :meth:`_next_idempotency_key`) and never cross the
            API boundary, because only :data:`_CALLER_CONTEXT_FIELDS` are sent.
    """

    def __init__(
        self,
        *,
        base_url: str,
        tenant_id: str,
        correlation_id: str,
        region: str | None = None,
        timeout: float = 60.0,
        credentials_provider: Any = None,
        request_fn: Any = None,
        caller_context: dict[str, str] | None = None,
    ) -> None:
        self.base_url = (base_url or "").rstrip("/")
        self.tenant_id = tenant_id
        self.correlation_id = correlation_id
        self.region = region or os.environ.get("AWS_REGION") or "us-east-1"
        self.timeout = timeout
        self._credentials_provider = credentials_provider
        self._request_fn = request_fn
        self.caller_context = {k: v for k, v in (caller_context or {}).items() if v}
        # Monotonic per client instance. A client lives for one node execution, so
        # this restarts at 0 when the node is retried — which is exactly what makes
        # a retry's keys match the original attempt's.
        self._call_index = 0

    # ------------------------------------------------------------------
    # Public verbs
    # ------------------------------------------------------------------

    def invoke(
        self,
        model: Any,
        input: dict[str, Any],
        *,
        mode: str = "chat",
        prompt: dict[str, Any] | None = None,
        stream: bool = False,
        metadata: dict[str, Any] | None = None,
        async_: bool = False,
    ) -> dict[str, Any]:
        """Invoke a chat/completion/multimodal model, inline or as a queued job.

        Args:
            model: Tagged model reference (alias / providerModel / string).
            input: Provider knobs (``maxTokens``, …) and, when no prompt is
                compiled, the messages.
            mode: Invocation mode; ``chat`` unless the model is multimodal.
            prompt: Optional Prompt Service reference to compile server-side.
            stream: Stream the response. Cannot be combined with ``async_``.
            metadata: Optional request metadata for cost attribution.
            async_: Run as an asynchronous job instead of inline. Trailing
                underscore because ``async`` is a Python keyword — the wire
                field is ``async``, matching :meth:`embed`.

        Returns:
            One of **two** shapes, distinguished by the presence of ``jobId``:

            * inline — the full response (``output``, ``usage``, ``provider``, …).
            * queued — ``{"jobId", "status", "statusUrl",
              "estimatedCompletionSeconds"}``. Read it with :meth:`get_job`, or
              let a ``wait-for-async-job`` node resume the execution on the
              ``ModelJobCompleted`` event rather than polling.

            Ask for async when the model is merely *slow*: API Gateway
            terminates a connection at 29 seconds and that is a hard service
            limit, so a model that needs longer cannot be reached inline at all —
            it answers a socket that no longer exists.

        Raises:
            ModelInvocationError: The service rejected the request or the
                provider failed.
            ValueError: ``stream`` and ``async_`` were both requested.
        """
        if stream and async_:
            # The service refuses this too, but a 422 after a round trip reads as
            # a service problem; there is no connection left to stream into once
            # the 202 has been returned.
            raise ValueError("stream cannot be combined with async_")
        body: dict[str, Any] = {
            "model": self._model_field(model),
            "mode": mode,
            "stream": stream,
            "input": input,
            "metadata": metadata or {},
        }
        if prompt is not None:
            body["prompt"] = prompt
        if async_:
            # Set only when asked, so an inline call sends the byte-identical
            # body it sent before this parameter existed. Every shipped AI node
            # takes that path, and none of them should change request shape to
            # buy a capability they do not use.
            body["async"] = True
        return self._post("/v1/models/invoke", body)

    def transcribe(
        self,
        model: Any,
        audio_url: str | None = None,
        *,
        audio_s3_uri: str | None = None,
        regions: list[dict[str, Any]] | None = None,
        language: str | None = None,
        translate: bool = False,
        diarize: bool = False,
        max_speakers: int | None = None,
        beam_size: int | None = None,
        initial_prompt: str | None = None,
        metadata: dict[str, Any] | None = None,
        async_: bool = False,
    ) -> dict[str, Any]:
        """Transcribe speech to text, returning OpenTimelineIO-timed segments.

        The audio is passed by URL rather than by value: API Gateway caps a
        request body at 10 MB (roughly seven minutes of 128 kbps audio), so
        inlining bytes would put an arbitrary ceiling on asset length. Mint a
        short-lived fetchable URL upstream — the ``presign-url`` node does
        exactly this — and the provider reads the bytes directly.

        Args:
            model: Tagged model reference (alias / providerModel / string). The
                model must have the ``transcribe`` capability.
            audio_url: Publicly fetchable URL of the audio, or of a video whose
                container carries the audio track. Optional only because a batch
                provider does not use it: Amazon Transcribe reads the S3 object
                itself, so it takes ``audio_s3_uri`` alone. One of the two is
                required. An external provider (fal, Meta) needs this one, and says
                so if it is missing — whether a URL is required is a property of the
                transport, which an alias does not reveal to the caller.
            audio_s3_uri: ``s3://`` location of the same audio, for models served by
                an INTERNAL transport. Those run in this account under their own
                execution role and read the object themselves, so presigning for them
                would mint a credential nobody needs and put an expiry on a job that
                may be queued. Passed ALONGSIDE ``audio_url`` rather than instead of
                it: the caller does not know which transport its alias resolves to,
                and the service picks whichever field its adapter needs. Ignored by
                every external provider.
            regions: Spans of the audio to transcribe, ``[{"startMs", "endMs"}]`` in
                asset-relative milliseconds, with ``endMs: 0`` (or absent) meaning "to
                the end of the file" — the same open-ended encoding the separation and
                structure paths use. Honoured only by transports that can crop, which
                today means the internal one; an external provider is handed a URL and
                transcribes all of it. Pass None or an empty list for the whole file.
            language: Optional ISO language hint; omit to let the provider
                auto-detect.
            translate: Translate to English instead of transcribing verbatim.
            diarize: Ask the provider to label who is speaking. Requestable but
                NOT guaranteed — support is per-endpoint, and one that does not
                diarize returns a good transcript with every ``speaker`` null.
                Read ``diarized`` on the result rather than inferring it from
                empty labels.
            max_speakers: Optional hint for how many distinct speakers to expect
                (1-32). A hint, never a constraint: voice identity binding
                resolves recurring speakers within an asset and must not be told
                the answer in advance.
            beam_size: Decoder beam width for a model that searches (m2cv6's
                ``asr_cfg.beam_size``, which it runs at 2). Omit for the model's own
                default, which for the internal ONNX ASR is 1 — greedy. Honoured only by
                transports that decode locally; an external provider has its own decoder
                settings and ignores it. COSTS LATENCY LINEARLY: the decoder runs one
                forward pass per beam per token, so a width of 2 roughly doubles decode
                time. On a long asset that can exceed the worker's wall.
            initial_prompt: Prior text to condition the decoder on (m2cv6's
                ``asr_cfg.initial_prompt``, whose default is ``""``). For injecting domain
                vocabulary — names, jargon, spellings — that a decoder would otherwise get
                consistently wrong. Not transcribed and absent from the output.
            metadata: Optional request metadata for cost attribution.
            async_: Queue the transcription as a job instead of running it inline.
                Trailing underscore because ``async`` is a Python keyword — the wire
                field is ``async``, matching :meth:`invoke` and :meth:`embed`.

                REQUIRED for a slow model, not merely an optimisation. API Gateway
                terminates a connection at 29 seconds and that is a hard service limit,
                so a model that needs longer cannot be reached inline at all — it
                answers a socket that no longer exists. Measured: ``whisper-small-onnx``
                decodes at RTF ~0.25 on its arm64 Lambda, so two minutes of audio takes
                ~30 s and the inline call dies with ``Sandbox.Timedout``, an error that
                names nothing useful. The queued path's worker has 900 s.

                An external provider that answers in a second or two is fine inline, so
                this is a per-model property the CALLER cannot infer from the alias — it
                does not know which transport the alias resolves to. Ask for async when
                the audio is long or the model is local.

        Returns:
            One of **two** shapes, distinguished by the presence of ``jobId``:

            * inline — the normalized result described below.
            * queued — ``{"jobId", "status", "statusUrl",
              "estimatedCompletionSeconds"}``. Read it with :meth:`get_job`, or let a
              ``wait-for-async-job`` node resume the execution on the
              ``ModelJobCompleted`` event rather than polling. The transcription result
              arrives under ``result.output`` with the same members as the inline shape.

            The inline (and queued ``result.output``) shape::

                {"text": str,
                 "language": str | None,
                 "segments": [{"timeRange": {"startTime": {"value", "rate"},
                                             "duration": {"value", "rate"}},
                               "text": str,
                               "speaker": str | None,
                               "confidence": float | None}]}

            ``timeRange`` is an OTIO ``TimeRange`` — ``start_time`` plus
            **duration**, never an end — which is the same shape the Asset
            Service's segment plane accepts, so segments need no reshaping to be
            written back. Only the case differs across the boundary: this REST
            payload spells the member ``startTime``, the domain and the
            EventBridge detail spell it ``start_time``.

        Raises:
            ModelInvocationError: The service rejected the request or the
                provider failed.
        """
        if not audio_url and not audio_s3_uri:
            raise ModelInvocationError("one of audio_url or audio_s3_uri must be given")
        audio_input: dict[str, Any] = {}
        if audio_url:
            audio_input["audioUrl"] = audio_url
        if audio_s3_uri:
            if not audio_s3_uri.startswith("s3://"):
                raise ModelInvocationError(
                    f"audio_s3_uri must be an s3:// URI, got {audio_s3_uri!r}"
                )
            audio_input["audioS3Uri"] = audio_s3_uri
        if regions:
            audio_input["regions"] = [
                {"startMs": int(r.get("startMs") or 0), "endMs": int(r.get("endMs") or 0)}
                for r in regions
                if isinstance(r, dict)
            ]
        if language:
            audio_input["language"] = language
        if translate:
            audio_input["translate"] = True
        if diarize:
            audio_input["diarize"] = True
            # Only meaningful alongside diarize, and only when positive — a zero or
            # negative count is not a weaker hint, it is a nonsensical one.
            if max_speakers is not None and max_speakers > 0:
                audio_input["maxSpeakers"] = int(max_speakers)
        # Only when the caller asked. Absent must mean "the model's own default" rather
        # than a number chosen here: sending 1 explicitly would override a provider whose
        # own default is wider, silently making its transcript worse.
        if beam_size is not None:
            audio_input["beamSize"] = int(beam_size)
        # Only when non-empty. m2cv6's default is "", and sending an empty string would be
        # a request to condition on nothing — which the image would have to special-case.
        if initial_prompt:
            audio_input["initialPrompt"] = str(initial_prompt)
        return self.invoke(
            model, audio_input, mode="audio-transcribe", metadata=metadata, async_=async_
        )

    def embed(
        self,
        model: Any,
        items: list[dict[str, Any]],
        *,
        async_: bool = False,
        options: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate embeddings for the given input items (order preserved).

        Args:
            model: Tagged model reference (alias / providerModel / string). The
                model must have the ``embed`` capability.
            items: ``[{id, modality, content}]``. Text items carry
                ``content.text``; media items carry ``content.s3Uri`` — media is
                referenced, never inlined, because API Gateway caps a request body
                at 10 MB and the provider reads the object itself.
            async_: Request the asynchronous job path. Required for models with no
                synchronous entry point (TwelveLabs Marengo Embed 2.7 / 3.0 on
                Bedrock, which are the only multimodal embedding models and
                implement no ``InvokeModel``). Named with a trailing underscore
                because ``async`` is a Python keyword.
            options: Optional ``{"dimension": int, "normalize": bool}``.
            metadata: Optional request metadata for cost attribution.

        Returns:
            One of **two** shapes, distinguished by the presence of ``jobId``:

            * inline — ``{"embeddings": [{"id", "vector", "metadata"}],
              "provider": {...}, "usage": {...}}``. A clip model contributes
              several consecutive entries for one item id, each with
              ``metadata.startMs`` / ``metadata.endMs``.
            * queued — ``{"jobId", "status", "statusUrl"}``. Poll
              :meth:`get_job`, or let a ``wait-for-async-job`` node resume the
              execution on the completion event.

            A caller that asked for one mode must check which it got: asking for
            inline from an async-only model raises rather than silently switching
            shape, but asking for async from a sync-only model answers inline.

        Raises:
            ModelInvocationError: The service rejected the request (including
                ``409 ASYNC_REQUIRED`` when inline was requested from an
                async-only model) or the provider failed.
        """
        body: dict[str, Any] = {
            "model": self._model_field(model),
            "async": bool(async_),
            "input": {"items": items},
            "metadata": metadata or {},
        }
        if options is not None:
            body["options"] = options
        return self._post("/v1/models/embed", body)

    def decide(
        self,
        model: Any,
        questions: dict[str, dict[str, Any]],
        *,
        state: Any = None,
        images: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ask the Strands Decider typed questions about a state and up to four frames.

        Args:
            model: Tagged model reference with the ``decide`` capability (the registry's
                ``internal/strands-decider-2b-v21-onnx-q8`` or an alias pointing at it).
            questions: ``{name: {"type": "noul" | "choice" | "score", "instructions": str,
                "criteria": ...}}`` — ``criteria`` is ``{option: rubric}`` for ``choice``,
                an ordered ``[level, ...]`` for ``score``, optional for ``noul``. Option
                names are what the answer's ``probabilities`` are keyed by.
            state: Text (or a JSON-able object) the questions are about. May be empty when
                the frames are the whole state.
            images: Up to four ``s3://`` frame references under the caller's tenant prefix
                in the derived or pipeline bucket. The service refuses anything else with
                403 before the model runs; the frames are read under the inference
                function's own role, never the caller's.
            metadata: Optional request metadata for cost attribution.

        Returns:
            ``{"model", "runtime", "answers": {name: {"type", "probabilities",
            "confidence", "choice" | "score" | "noul", ...}}, "usage", "latencyMs",
            "diagnostics"}``. ``confidence`` is the engine's calibrated value
            (``(N*p_max-1)/(N-1)`` for choice/noul, normalised spread for score).

        Note:
            Synchronous. A 4-frame, 5-question request runs ~30 s on CPU — over API
            Gateway's budget — so pipeline nodes keep requests small per call (one batch of
            frames, a few questions) and run batches concurrently; a 504
            ``DECIDE_TIMEOUT`` names the shape that overran.

        Raises:
            ModelInvocationError: validation (422), tenant boundary (403), capability not
                declared (422), timeout (504) or a model failure.
        """
        if not questions:
            raise ValueError("decide() needs at least one question")
        if images is not None and len(images) > 4:
            raise ValueError("decide() accepts at most four images")
        body: dict[str, Any] = {
            "model": self._model_field(model),
            "questions": questions,
        }
        if state is not None:
            body["state"] = state
        if images:
            body["images"] = list(images)
        if metadata:
            body["metadata"] = metadata
        return self._post("/v1/models/decide", body)

    def generate_image(
        self,
        model: Any,
        prompt: str,
        *,
        config: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        image: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit an async image-generation job; returns ``{jobId, status, statusUrl}``.

        ``image`` is a source image for an image-to-image model, as a media reference
        (``{"kind": "asset", "assetId": ...}``; the Models Service resolves it). ``options``
        are model options such as ``strength``.
        """
        image_input: dict[str, Any] = {"prompt": prompt}
        if config:
            image_input["config"] = config
        if image:
            image_input["image"] = image
        if options:
            image_input["options"] = options
        body = {
            "model": self._model_field(model),
            "input": image_input,
            "metadata": metadata or {},
        }
        return self._post("/v1/models/generate/image", body)

    def segment(
        self,
        model: Any,
        image: dict[str, Any],
        *,
        text: str | None = None,
        boxes: list[dict[str, Any]] | None = None,
        points: list[dict[str, Any]] | None = None,
        options: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit an async segmentation job (``POST /v1/models/segment``): ``{jobId, …}``.

        A Segment Anything model finds instances in one image: SAM 2 the objects positive
        ``boxes`` or ``points`` mark (or every object, with no prompt), SAM 3 every instance of a
        ``text`` concept or of boxes. ``image`` is a media reference
        (``{"kind": "asset", "assetId": ...}`` or ``{"kind": "url", "url": ...}``). The job's
        result lists each instance's score, box and stored PNG mask.
        """
        seg_input: dict[str, Any] = {"image": image}
        if text:
            seg_input["text"] = text
        if boxes:
            seg_input["boxes"] = list(boxes)
        if points:
            seg_input["points"] = list(points)
        if options:
            seg_input["options"] = options
        body = {
            "model": self._model_field(model),
            "input": seg_input,
            "metadata": metadata or {},
        }
        return self._post("/v1/models/segment", body)

    def vision(
        self,
        model: Any,
        images: list[str],
        *,
        top_k: int | None = None,
        threshold: float | None = None,
    ) -> dict[str, Any]:
        """Classify images or detect objects in them (``POST /v1/models/vision``), inline.

        Args:
            model: A ``vision`` model on the ``internal-lambda`` transport; the route
                refuses any other.
            images: 1 to 8 ``s3://`` references under the tenant's derived
                ``tenant/{t}/assets/`` or pipeline ``executions/{t}/`` prefix. The model
                function reads them under its own role.
            top_k: Labels per image for a classifier, 1 to 20.
            threshold: Minimum detection score, 0 to 1.

        Returns:
            The route's answer: ``results[]`` per image, with ``labels`` or ``detections``
            as the model's task decides.

        Raises:
            ValueError: An argument the route would refuse with 400.
            ModelInvocationError: The service refused or the model failed.
        """
        if not images or len(images) > VISION_MAX_IMAGES:
            raise ValueError(f"vision() takes 1 to {VISION_MAX_IMAGES} images, got {len(images)}")
        if any(not isinstance(i, str) or not i.startswith("s3://") for i in images):
            raise ValueError("vision() images must be s3:// URIs")
        options: dict[str, Any] = {}
        if top_k is not None:
            if not 1 <= int(top_k) <= 20:
                raise ValueError("top_k must be 1 to 20")
            options["topK"] = int(top_k)
        if threshold is not None:
            if not 0 <= float(threshold) <= 1:
                raise ValueError("threshold must be 0 to 1")
            options["threshold"] = float(threshold)
        body: dict[str, Any] = {
            "model": self._model_field(model),
            "input": {"images": list(images)},
        }
        if options:
            body["options"] = options
        return self._post("/v1/models/vision", body)

    def generate_audio(
        self,
        model: Any,
        prompt: str,
        *,
        duration_seconds: int | None = None,
        voice_id: str | None = None,
        source_asset_ids: list[str] | None = None,
        options: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Submit an audio generation job (``POST /v1/models/generate/audio``).

        Counted against the run's ``pipelines.maxGenerationsPerRun`` by the Models
        Service. The ``Idempotency-Key`` is the same per-call key every verb sends, so a
        retried node rejoins its job and is not counted twice.

        Args:
            model: Alias or provider reference with audio generation.
            prompt: The text to speak or the sound to make.
            duration_seconds: 1 to 60.
            voice_id: Voice for a text-to-speech model.
            source_asset_ids: Assets this audio derives from (at most 8).
            options: Endpoint-specific fields.
            metadata: Request metadata for cost attribution.
            wait_seconds: Wait for the job inline, 0 to 25. ``None`` uses the route's default.

        Returns:
            The job envelope (``jobId``, ``status``, ...), the handle ``models_jobs`` reads.

        Raises:
            ValueError: An argument the route would refuse with 400.
            GenerationLimitReached: 429 ``RUN_GENERATION_LIMIT``; no job was written.
            ModelInvocationError: Any other refusal, including 400 ``RUN_ID_REQUIRED``,
                which is a layer bug: the client always sends the run id.
        """
        audio_input: dict[str, Any] = {"prompt": prompt}
        if voice_id:
            audio_input["voiceId"] = voice_id
        return self._generate(
            "/v1/models/generate/audio",
            model,
            audio_input,
            duration_seconds=duration_seconds,
            source_asset_ids=source_asset_ids,
            options=options,
            metadata=metadata,
            wait_seconds=wait_seconds,
        )

    def generate_video(
        self,
        model: Any,
        prompt: str | None = None,
        *,
        image_url: str | None = None,
        image: dict[str, Any] | None = None,
        duration_seconds: int | None = None,
        source_asset_ids: list[str] | None = None,
        options: dict[str, Any] | None = None,
        metadata: dict[str, Any] | None = None,
        wait_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Submit a video generation job (``POST /v1/models/generate/video``).

        Same counting, key and errors as :meth:`generate_audio`. Needs a ``prompt``, an
        ``image_url`` (HTTPS or ``data:`` URI) or an ``image`` media reference
        (``{"kind": "asset", "assetId": ...}``); never both image forms.
        """
        if image_url and image:
            raise ValueError("give either image_url or image, not both")
        if not prompt and not image_url and not image:
            raise ValueError("generate_video() needs a prompt, image_url or image")
        video_input: dict[str, Any] = {}
        if prompt:
            video_input["prompt"] = prompt
        if image_url:
            video_input["imageUrl"] = image_url
        if image:
            video_input["image"] = image
        return self._generate(
            "/v1/models/generate/video",
            model,
            video_input,
            duration_seconds=duration_seconds,
            source_asset_ids=source_asset_ids,
            options=options,
            metadata=metadata,
            wait_seconds=wait_seconds,
        )

    def _generate(
        self,
        path: str,
        model: Any,
        gen_input: dict[str, Any],
        *,
        duration_seconds: int | None,
        source_asset_ids: list[str] | None,
        options: dict[str, Any] | None,
        metadata: dict[str, Any] | None,
        wait_seconds: int | None,
    ) -> dict[str, Any]:
        """Shared body for the counted generation routes (audio, video)."""
        if duration_seconds is not None:
            if not 1 <= int(duration_seconds) <= 60:
                raise ValueError("duration_seconds must be 1 to 60")
            gen_input["durationSeconds"] = int(duration_seconds)
        if source_asset_ids:
            gen_input["sourceAssetIds"] = list(source_asset_ids)
        if options:
            gen_input["options"] = options
        body: dict[str, Any] = {
            "model": self._model_field(model),
            "input": gen_input,
            "metadata": metadata or {},
        }
        if wait_seconds is not None:
            body["waitSeconds"] = int(wait_seconds)
        return self._post(path, body)

    def get_job(self, job_id: str) -> dict[str, Any]:
        """Fetch an async job's status/result: ``GET /v1/models/jobs/{jobId}``.

        Returns the job envelope (``status`` plus ``mediaOutputs``/``result``
        once the job has completed). Used by nodes to poll an async job —
        e.g. image generation — to completion.

        A LARGE result is resolved here rather than by the caller. The Models Service
        spills any job payload over ~400 KB to S3 and answers with
        ``resultRef: {url, expiresAt, sizeBytes}`` and NO ``result`` at all
        (``models/infra/job-payload-store.ts``). That is a transport detail of one
        service, and leaving it to consumers meant every node had to know about it:
        ``voice-embed`` did not, so a 20-minute asset — whose speaker embeddings came
        to 777 KB — failed with "voiceprint job … succeeded without an items list
        (result keys: [])". The job HAD succeeded; the result was simply somewhere else.

        Resolving it in the client fixes that for every consumer at once, including the
        ones that have not hit their own threshold yet: a long enough transcript spills
        exactly the same way.

        Best-effort by design. If the download fails the envelope is returned with
        ``resultRef`` intact and no ``result``, which is the status quo — a caller that
        cannot read the result still gets the job's real status, and the failure is
        reported by whatever the caller already says about a missing result rather than
        being replaced by a download error that hides it.
        """
        if not job_id:
            raise ModelInvocationError("job_id must be non-empty")
        job = self._request("GET", f"/v1/models/jobs/{job_id}")
        return self._resolve_result_ref(job)

    def _resolve_result_ref(self, job: dict[str, Any]) -> dict[str, Any]:
        """Inline a spilled job result, leaving the envelope otherwise untouched."""
        if not isinstance(job, dict) or job.get("result") is not None:
            return job
        ref = job.get("resultRef")
        if not isinstance(ref, dict):
            return job
        url = str(ref.get("url") or "")
        if not url.startswith("https://"):
            return job

        # A PRESIGNED S3 URL: no auth header, no SigV4, no idempotency key. Signing it
        # like a Models Service call would send two sets of credentials and S3 rejects
        # that ("only one auth mechanism allowed"), so this deliberately does not go
        # through _request.
        request_fn = self._request_fn or self._default_request_fn()
        try:
            resp = request_fn("GET", url, data=None, headers={}, timeout=self.timeout)
            status = getattr(resp, "status_code", None)
            if status is None or status >= 400:
                return job
            payload = resp.json()
        except Exception:
            return job

        # The spilled object is the result itself, not another {data, meta} envelope.
        return {**job, "result": payload}

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _model_field(model: Any) -> Any:
        """Map a tagged ModelRef (or string) to the service's ``model`` field."""
        if isinstance(model, str):
            if not model:
                raise ModelInvocationError("model reference string must be non-empty")
            return model
        if not isinstance(model, dict):
            raise ModelInvocationError("model reference must be a string or a dict")

        kind = model.get("kind")
        if kind == "alias" or ("aliasId" in model and kind is None):
            alias_id = model.get("aliasId")
            if not alias_id:
                raise ModelInvocationError("alias reference requires a non-empty aliasId")
            return {"aliasId": alias_id}
        if kind == "providerModel" or ("providerId" in model and "providerModelId" in model):
            provider_id = model.get("providerId")
            provider_model_id = model.get("providerModelId")
            if not provider_id or not provider_model_id:
                raise ModelInvocationError(
                    "providerModel reference requires providerId and providerModelId",
                )
            field: dict[str, Any] = {
                "providerId": provider_id,
                "providerModelId": provider_model_id,
            }
            if model.get("region"):
                field["region"] = model["region"]
            return field
        raise ModelInvocationError(
            "model reference must be {kind:'alias',aliasId} or "
            "{kind:'providerModel',providerId,providerModelId,region?}",
        )

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", path, body)

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not self.base_url:
            raise ModelInvocationError(
                "MODELS_SERVICE_URL is not configured; the node cannot reach the Models Service",
            )
        url = f"{self.base_url}{path}"
        # Attach this node's identity once, here, rather than in each verb. Every
        # request the client makes then carries it, so a new verb cannot ship
        # unattributed by omission. Camel-cased because it crosses the API
        # boundary into a TypeScript service.
        if body is not None and self.caller_context and "callerContext" not in body:
            body = {**body, "callerContext": _camel_caller_context(self.caller_context)}
        payload = json.dumps(body) if body is not None else ""
        # Derived ONCE per logical call, here — outside the retry loop below and
        # outside any retry the transport performs. That is the whole mechanism: a
        # retry of the same call must present the same key so the Models Service
        # recognises it and hands back the job already in flight, rather than
        # starting and billing a second invocation of a model that can run for
        # fifteen minutes.
        idempotency_key = self._next_idempotency_key()
        headers = self._signed_headers(method, url, payload, idempotency_key)

        request_fn = self._request_fn or self._default_request_fn()
        started = time.perf_counter()
        try:
            resp = request_fn(method, url, data=payload, headers=headers, timeout=self.timeout)
        except Exception as exc:
            call_recorder.record(
                kind="models",
                target=url,
                operation=f"{method.upper()} {path}",
                request={"headers": call_recorder.headers(headers), "body": body},
                duration_ms=(time.perf_counter() - started) * 1000,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise

        status = getattr(resp, "status_code", None)
        try:
            parsed = resp.json()
        except Exception:  # non-JSON body
            parsed = {}
        # The request as sent (signed headers are dropped by the recorder's
        # allowlist) and the Models Service's answer, envelope included.
        call_recorder.record(
            kind="models",
            target=url,
            operation=f"{method.upper()} {path}",
            request={"headers": call_recorder.headers(headers), "body": body},
            response={
                "headers": call_recorder.headers(getattr(resp, "headers", None)),
                "body": parsed,
            },
            status=status,
            duration_ms=(time.perf_counter() - started) * 1000,
        )

        if status is None or status >= 400:
            err = parsed.get("error", {}) if isinstance(parsed, dict) else {}
            message = err.get("message") or f"Models Service returned status {status}"
            if status == 429 and err.get("code") == RUN_GENERATION_LIMIT:
                details = err.get("details")
                details = details if isinstance(details, dict) else {}
                raise GenerationLimitReached(
                    message,
                    code=err.get("code"),
                    status_code=status,
                    limit=_int_or_none(details.get("limit")),
                    used=_int_or_none(details.get("used")),
                )
            raise ModelInvocationError(message, code=err.get("code"), status_code=status)

        # The service wraps success bodies in a {data, meta} envelope.
        if isinstance(parsed, dict) and "data" in parsed:
            return parsed["data"]
        return parsed if isinstance(parsed, dict) else {}

    def _next_idempotency_key(self) -> str | None:
        """Derive a de-duplication key for the next call this client makes.

        ``sha256(execution_id:node_ref:chunk_index:call_index)``, and each part is load-bearing:

        * ``execution_id`` and ``node_ref`` make the key stable when Step Functions
          retries the node — the same execution re-running the same node produces the
          same keys, so the retry rejoins the job already in flight instead of
          starting a second billed one.
        * ``node_ref`` is the node INSTANCE id (``n_detect_submit``), not the node type.
          Keyed on the type, two instances of one node in one pipeline presented the
          same key for their first call, and the Models Service handed the second the
          first one's job. Observed live: a pipeline with a music-detection submit and a
          music-identification submit — both ``audio-analysis-submit`` — had its
          identification step receive the detection job, so its wait registered on a job
          that had already finished and the execution hung until aborted. The type is
          the fallback only when no instance id is known (an ad-hoc caller), so such a
          caller's keys are what they were.
        * ``chunk_index`` distinguishes MAP ITERATIONS. Without it, every iteration of a
          fanned-out node presents the same key: they share the execution and the node id,
          and each runs in its own fresh Lambda so ``call_index`` restarts at 0. The Models
          Service then deduplicates them and hands every iteration the FIRST one's job.
          Measured on an 11-window transcription fan-out: all 11 chunk outputs came back
          byte-identical, each carrying one window's cues, and the run reported success with
          a transcript that was one window repeated eleven times. Empty outside a Map, so a
          non-Map node's key is byte-for-byte what it was.
        * ``call_index`` keeps two DIFFERENT calls from the same node apart. Hashing
          the request body instead would look equivalent and is not: a node that
          deliberately invokes the same model twice with identical input would have
          its second call silently answered with the first one's job.

        Returns ``None`` when the node has no execution identity to key on (a local
        or ad-hoc caller). The service then derives its own key as a backstop, so
        the protection degrades rather than disappearing.
        """
        execution_id = self.caller_context.get("execution_id")
        node_ref = self.caller_context.get("instance_id") or self.caller_context.get("node_id")
        if not execution_id or not node_ref:
            return None

        index = self._call_index
        self._call_index += 1
        chunk_index = self.caller_context.get("chunk_index") or ""
        return hashlib.sha256(
            f"{execution_id}:{node_ref}:{chunk_index}:{index}".encode()
        ).hexdigest()

    def _signed_headers(
        self, method: str, url: str, payload: str, idempotency_key: str | None = None
    ) -> dict[str, str]:
        base_headers = {
            "Content-Type": "application/json",
            "X-Tenant-Id": self.tenant_id,
            CORRELATION_HEADER: self.correlation_id,
            # Informational for a node: the authorizer resolves the caller from
            # the identity proof below, and a pipeline role is only pipeline-node.
            SOURCE_SERVICE_HEADER: PIPELINE_NODE_SERVICE_ID,
        }
        if idempotency_key:
            # Also in base_headers, and so also covered by the signature: a header
            # that decides whether a fifteen-minute model call is billed again is
            # not one to leave outside the signed set.
            base_headers[IDEMPOTENCY_HEADER] = idempotency_key
        credentials = self._get_credentials()
        if credentials is None:
            # Unsigned (e.g. unit tests / local without credentials).
            return base_headers
        try:
            from botocore.auth import SigV4Auth
            from botocore.awsrequest import AWSRequest
        except ImportError as exc:  # pragma: no cover - botocore ships in the Lambda runtime
            raise ModelInvocationError(
                "botocore is required to sign Models Service requests",
            ) from exc
        from medialake_node_core.identity_proof import (
            IDENTITY_PROOF_HEADER,
            audience_for_url,
            mint_identity_proof,
        )

        frozen = (
            credentials.get_frozen_credentials()
            if hasattr(credentials, "get_frozen_credentials")
            else credentials
        )
        # The verifiable caller identity (a presigned sts:GetCallerIdentity) —
        # what the custom authorizer checks, since API Gateway does not verify
        # SigV4 on custom-authorized methods. Inside the signature like the rest.
        base_headers[IDENTITY_PROOF_HEADER] = mint_identity_proof(
            audience=audience_for_url(url), credentials=frozen, region=self.region
        )
        # And the caller proof, inside the signature too: the authorizer binds a
        # proven node to its pipeline role's tenant.
        base_headers.update(caller_proof_headers(url, credentials))
        aws_request = AWSRequest(method=method, url=url, data=payload, headers=base_headers)
        SigV4Auth(frozen, "execute-api", self.region).add_auth(aws_request)
        return dict(aws_request.headers)

    def _get_credentials(self) -> Any:
        if self._credentials_provider is not None:
            return self._credentials_provider()
        try:
            import boto3

            return boto3.Session().get_credentials()
        except Exception:  # no creds available (tests/local)
            return None

    @staticmethod
    def _default_request_fn() -> Any:
        try:
            import requests
        except ImportError as exc:  # pragma: no cover - only on a broken layer
            raise ModelInvocationError(
                "the 'requests' library is not installed; ModelsClient cannot issue HTTP requests",
            ) from exc
        return requests.request


#: snake_case node-context field -> camelCase API field. Only these cross the
#: boundary: the Models Service rejects unknown callerContext keys, because a key
#: its cost views cannot project would imply attribution no query can honour.
_CALLER_CONTEXT_FIELDS = {
    "pipeline_id": "pipelineId",
    "node_id": "nodeId",
    "execution_id": "executionId",
    "root_execution_id": "rootExecutionId",
    "node_run_id": "nodeRunId",
}


def _camel_caller_context(caller_context: dict[str, str]) -> dict[str, str]:
    """Translate node-context ids to the API's camelCase caller context.

    Business fields are snake_case internally and camelCase over the wire, so the
    translation happens once, here, rather than at each call site.
    """
    out: dict[str, str] = {}
    for snake, camel in _CALLER_CONTEXT_FIELDS.items():
        value = caller_context.get(snake) or caller_context.get(camel)
        if value:
            out[camel] = str(value)
    return out
