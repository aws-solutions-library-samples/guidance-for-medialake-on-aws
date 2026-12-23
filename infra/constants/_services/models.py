"""Models Service constants.

Re-exported from the ``constants`` package (see ``constants/__init__``). The Models
Service construct itself is ``constructs/domain/models_service.py``.
"""

from __future__ import annotations

from typing import Final

from constants._bedrock import BedrockModels


class ModelsServiceConstants:
    """Constants for the Models Service."""

    #: Runtime-data bucket key prefix for the AudioShake provider's I/O:
    #: cropped region WAVs under ``async-input/``, streamed stems plus the result manifest
    #: under ``async-output/results/{tenantId}/{jobId}/``. Mirrors the SageMaker async I/O
    #: layout (``audio-models/{model_id}/async-*``, the ``sagemaker-async`` driver's
    #: ``io_paths`` in ``backend/src/models/runtime/drivers/sagemaker_async/names.py``).
    #:
    #: Living under ``audio-models/`` is load-bearing. Per-pipeline node roles are granted
    #: ``audio-models/*`` on the runtime-data bucket (``AUDIO_MODELS_PREFIX`` in
    #: ``backend/src/pipelines/infra/provisioner.py``), and that grant is what lets
    #: ``separation-collect`` and ``stem-register`` read AudioShake results the same way
    #: they read SageMaker results. If this moves outside that tree, those nodes fail with
    #: AccessDenied on the results they waited for.
    AUDIOSHAKE_IO_PREFIX: Final = "audio-models/audioshake"

    #: Runtime-data bucket roots of the runtime-model async I/O contract
    #: ``audio-models/<id>/async-*`` for audio
    #: models (the path pipeline nodes already build) and ``models-io/<id>/async-*`` for
    #: every other model. The Models Service's S3 grants are derived from these, so the
    #: grant cannot name a root the driver does not write.
    RUNTIME_IO_ROOTS: Final = ("audio-models", "models-io")
    #: Root prefix of async invocation output, job payloads and generated media in the
    #: runtime-data bucket (``models/{tenantId}/...``). Must match ``outputPrefixFor`` in
    #: ``infra/bedrock-async-invoke.ts``. Not under ``tenants/``: per-pipeline roles hold
    #: a grant on ``tenants/{tenant}/*`` and must not reach this output.
    ASYNC_OUTPUT_ROOT: Final = "models"
    #: The transfer broker's home staging prefix in the pipeline bucket.
    #: Must match ``TRANSFER_STAGING_ROOT`` in ``application/transfer-broker.ts``.
    TRANSFER_STAGING_ROOT: Final = "modelctl-transfer"
    #: The suffix the transport stages requests under (``s3:PutObject``).
    RUNTIME_IO_INPUT_SUFFIX: Final = "async-input"
    #: The suffixes the transport polls and reads results from (``s3:GetObject``).
    RUNTIME_IO_RESULT_SUFFIXES: Final = ("async-output", "async-failure")

    #: Built-in aliases every tenant gets. Seeded by the catalog
    #: sync worker when the tenant's first Bedrock provider finishes its first sync;
    #: re-pointable but never deletable or disableable. ``targets`` is per Region
    #: (``"*"`` is the fallback) and names a Bedrock provider model; an alias whose
    #: target is not in that Region's catalog is created ``not_ready`` and reported by
    #: the fit check until the model appears. Shipped prompts recommend these ids.
    #: Delivered to the worker as ``BUILT_IN_ALIASES_JSON``.
    BUILT_IN_ALIASES: Final[dict[str, dict[str, object]]] = {
        "default-text": {
            "displayName": "Default text model",
            "capability": "chat",
            "targets": {"*": BedrockModels.STANDARD_SONNET},
        },
        "default-vision": {
            "displayName": "Default vision model",
            "capability": "chat",
            "targets": {"*": BedrockModels.STANDARD_SONNET},
        },
        "default-video-understanding": {
            "displayName": "Default video understanding model",
            "capability": "video",
            "targets": {"*": "twelvelabs.pegasus-1-2-v1:0"},
        },
        "video-segmentation": {
            "displayName": "Video segmentation model",
            "capability": "video",
            "targets": {"*": "twelvelabs.pegasus-1-2-v1:0"},
        },
        "default-image": {
            "displayName": "Default image generation model",
            "capability": "image",
            "targets": {"*": "amazon.nova-canvas-v1:0"},
        },
        "default-video": {
            "displayName": "Default video generation model",
            "capability": "video",
            "targets": {"*": "amazon.nova-reel-v1:1"},
        },
        "default-speech": {
            "displayName": "Default speech-to-text model",
            "capability": "transcribe",
            "targets": {"*": "amazon.nova-sonic-v1:0"},
        },
    }
