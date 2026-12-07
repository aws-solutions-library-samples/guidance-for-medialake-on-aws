"""Identity feature-flag constants — env var names + SSM paths.

The three identity configuration blocks (``faces`` / ``shots`` /
``onnx``) are resolved at SYNTH from ``infra/base-config.json``, so every
build-time decision — which nodes deploy, which schemas seed, which pipeline
templates ship — reads the config object directly and needs nothing from here.

What this module exists for is the RUNTIME half. Three of the flags change what a
request is allowed to do, not merely what exists:

- ``faces.enrollment_enabled`` — whether the face-attach route exists at all, and
  whether ``GET /entities/face-collection`` reports a collection.
- ``faces.unattended_identities`` — whether a transition may be authorized by a
  ``policyRef`` instead of a review, and whether a pipeline may deploy with a
  ``review_mode`` other than ``required``.
- ``faces.auto_accept_matches`` / ``faces.celebrity_naming_enabled`` — read by the
  face nodes, which are provisioned at runtime by the pipeline provisioner and so
  cannot receive a synth-time prop.

Those reach their consumers two ways, deliberately both:

**Env vars** on the Lambdas that enforce the flag on a request path. An env var is
read once at cold start with no IAM call and no failure mode — the right shape for
a check that runs on every request.

**SSM parameters** for consumers in other stacks and for runtime-provisioned node
Lambdas. Publishing rather than passing keeps the flags from becoming a
cross-stack dependency: the Entity Service does not have to be a build-time
dependency of the pipeline provisioner just to tell it whether unattended naming
is permitted.

"""

from __future__ import annotations

# =============================================================================
# Identity Feature Flags
# =============================================================================


class IdentityFeatures:
    """Env var names + SSM paths for the identity feature flags."""

    #: Whether the face-recognition feature is deployed at all.
    ENV_FACES_ENABLED = "FACES_ENABLED"

    #: Whether ``face-suggest`` runs and a persistent collection is ever READ.
    ENV_FACES_SUGGESTION_ENABLED = "FACES_SUGGESTION_ENABLED"

    #: Whether a match at or above the auto-accept floor writes ``personId``
    #: directly, or becomes a pre-filled naming review instead.
    ENV_FACES_AUTO_ACCEPT_MATCHES = "FACES_AUTO_ACCEPT_MATCHES"

    #: The ONE place face-vector storage is decided. Gates the face-attach route
    #: and tenant-collection provisioning.
    ENV_FACES_ENROLLMENT_ENABLED = "FACES_ENROLLMENT_ENABLED"

    #: Whether a transition may be authorized by a ``policyRef`` (a machine) rather
    #: than a ``reviewId`` (a human).
    ENV_FACES_UNATTENDED_IDENTITIES = "FACES_UNATTENDED_IDENTITIES"

    #: Whether ``RecognizeCelebrities`` is called.
    ENV_FACES_CELEBRITY_NAMING_ENABLED = "FACES_CELEBRITY_NAMING_ENABLED"

    #: The ONE place voiceprint storage is decided (``faces.voice_enrollment_enabled``).
    #: Gates voice evidence on the Entity Service and caps a tenant's voiceprint switch.
    ENV_VOICES_ENROLLMENT_ENABLED = "VOICES_ENROLLMENT_ENABLED"

    #: The physical S3 Vectors index holding speaker voiceprints
    #: (``vidx-audio-speaker-segment``, ordinal 10). The only index the entities
    #: roles may delete voice vectors from.
    VOICE_VECTOR_INDEX = "vec-s3-0010"

    #: The tenant voice registry's cluster centroids: one vector per
    #: active voice cluster, key = the cluster id. Dedicated and ROUTE-LESS on purpose —
    #: not a vector-plane declaration, so no indexes route, pipeline or search profile
    #: can query a biometric registry; only the entities roles hold a grant on it.
    VOICE_CLUSTER_INDEX_SPEC = {
        "construct_id": "VoiceClusterIndex",
        "index_name": "vec-s3-voice-cluster",
        "dimension": 256,
        "distance_metric": "cosine",
        "data_type": "float32",
    }
    VOICE_CLUSTER_INDEX = "vec-s3-voice-cluster"

    #: Whether shot detection is deployed.
    ENV_SHOTS_ENABLED = "SHOTS_ENABLED"

    #: Whether the ONNX inference runtime is deployed.
    ENV_ONNX_ENABLED = "ONNX_ENABLED"

    #: The literal an env var carries for "on". Lower-case exactly so a consumer
    #: can compare without normalizing, and so a value CDK stringified from a
    #: Python bool (``"True"``) never reads as truthy by accident — the flags are
    #: written through :meth:`env_value`, never with ``str(bool)``.
    TRUE = "true"
    FALSE = "false"

    # -----------------------------------------------------------------
    # Face indexes (tenant-face-indexes)
    # -----------------------------------------------------------------
    #: Custom indexes per tenant. Mirrored in ``domain.face_collection`` and
    #: ``shared_utilities.identity_features``; bounds ``identify``'s fan-out (one
    #: SearchFacesByImage per index per probe), not storage.
    MAX_CUSTOM_FACE_INDEXES = 10

    #: How long a ``provisioning`` claim is honoured before a later caller takes it
    #: over. Mirrors ``domain.face_collection.CLAIM_LEASE_SECONDS``.
    FACE_INDEX_CLAIM_LEASE_SECONDS = 120

    #: The provisioning worker + its reconciliation sweep.
    FACE_INDEX_WORKER_FUNCTION = "entities-provision-face-index"
    FACE_INDEX_WORKER_DLQ = "entities-provision-face-index-dlq"
    FACE_INDEX_WORKER_RETRY_ATTEMPTS = 2

    #: Same cadence as the hydration sweep, and the same argument: this is the
    #: backstop for events that went missing, so the interval is the longest a
    #: tenant may sit without a default index. Two clocks for one class of failure
    #: would give an operator two windows to reason about.
    FACE_INDEX_SWEEP_SCHEDULE_HOURS = 6

    #: EMF metrics the worker publishes. Explicit namespace + ``service`` dimension
    #: (same shape as ``EntityViewDrift``) so the alarm reads exactly what the
    #: worker writes rather than a per-function default dimension.
    FACE_INDEX_METRIC_NAMESPACE = "MediaLake/FaceIndexes"
    FACE_INDEX_METRIC_SERVICE = "face-index-provisioner"
    FACE_INDEX_SEED_GAP_METRIC = "FaceIndexSeedGaps"

    #: The deploy-time seed's service principal (registered in the API stack's
    #: service registry with ``platform.tenants:read`` only).
    FACE_INDEX_SEED_SOURCE_SERVICE = "entities-seed"

    # -----------------------------------------------------------------
    # Rekognition action sets
    # -----------------------------------------------------------------
    # Mirrored in ``shared_utilities.identity_features`` for the runtime side
    # (``pipelines.infra.provisioner`` builds the inline grant on each
    # per-pipeline role). The duplication is forced, not chosen: a CDK synth runs
    # without the Lambda layers on its path, so this stack cannot import the
    # layer, and a Lambda cannot import ``infra``. A parity test
    # (``infra/tests/stacks/test_pipelines_service_stack.py``) asserts the two
    # copies are identical — which matters because the boundary here is a CEILING
    # over the runtime grant: an action missing from this side silently caps the
    # grant, and the resulting ``AccessDenied`` names neither file.
    #
    # Grouped by RESOURCE SCOPE, which is what carries the isolation.

    #: Stateless detection. These APIs take an image and return analysis — there is
    #: no collection, so nothing to scope to and ``*`` is the only expressible
    #: form. Kept separate so that ``*`` can never drift onto collection actions.
    #: ``DetectLabels`` serves ``face-name`` 1.4.0's on-screen check (is a named face
    #: shown on a laptop, a television, a monitor?) and takes no collection either.
    REKOGNITION_DETECTION_ACTIONS: tuple[str, ...] = (
        "rekognition:DetectFaces",
        "rekognition:DetectLabels",
        "rekognition:RecognizeCelebrities",
    )

    #: Transient per-execution collections used for clustering — the ONLY place a
    #: pipeline role may write face vectors. The collection is created and
    #: destroyed inside one execution, so vectors there are not persistent
    #: biometrics.
    REKOGNITION_TRANSIENT_COLLECTION_ACTIONS: tuple[str, ...] = (
        "rekognition:CreateCollection",
        "rekognition:DeleteCollection",
        "rekognition:DescribeCollection",
        "rekognition:IndexFaces",
        "rekognition:SearchFaces",
        # `face-cluster` indexes each single-face crop into the transient collection and
        # then searches THAT collection. Both `SearchFaces` (by face id, which is what it
        # uses) and `SearchFacesByImage` are granted: the by-id form needs no image bytes
        # and no second face detection, and switching between them must not be an IAM
        # change. Granted only on the tenant pattern, a real run failed twice over: first
        # "no identity-based policy allows" (the inline statement, from the layer's copy
        # of this tuple), then "no permissions boundary allows" — this copy, which is
        # what the boundary below is built from. A parity test now holds the two equal.
        "rekognition:SearchFacesByImage",
    )

    #: Transient face collections owned by the entities domain (person-faces):
    #: ``{prefix}-{env}-ft-{hour|run}-{tenant_hash8}-{k}``. Mirrored in
    #: ``shared_utilities.identity_features``.
    TRANSIENT_SCOPED_INFIX: str = "ft-"
    TRANSIENT_HOUR_INFIX: str = "ft-hour-"
    TRANSIENT_RUN_INFIX: str = "ft-run-"

    #: The tenant's face-cluster registry collection (person-faces):
    #: ``{prefix}-{env}-fc-{slug}-{hash8}``. Holds unnamed-face vectors only; it is never
    #: a face index, never searched by ``identify`` and is deleted by the face purge.
    #: Mirrored in ``shared_utilities.identity_features``.
    FACE_CLUSTER_COLLECTION_INFIX: str = "fc-"

    #: What the Entities API does on the registry collection (person-faces).
    REKOGNITION_FACE_CLUSTER_ACTIONS: tuple[str, ...] = (
        "rekognition:CreateCollection",
        "rekognition:DescribeCollection",
        "rekognition:IndexFaces",
        "rekognition:SearchFacesByImage",
        "rekognition:SearchFaces",
        "rekognition:DeleteFaces",
        "rekognition:ListFaces",
    )

    #: Tenant collections — READ ONLY. ``IndexFaces`` and ``DeleteFaces`` are
    #: absent by design: persistent biometric writes are reachable only through the
    #: Entity Service's face-attach route, and erasure only through the erasure
    #: worker, each under its own CDK-defined role.
    REKOGNITION_TENANT_COLLECTION_READ_ACTIONS: tuple[str, ...] = (
        "rekognition:SearchFacesByImage",
        "rekognition:DescribeCollection",
    )

    #: Tenant collections — the WRITE half, held by the Entity Service API role and
    #: nothing else in the deployment. ``CreateCollection`` is here because
    #: provisioning is a consequence of the first face attachment rather than
    #: an operator action, so its only caller is the attach route.
    #:
    #: ``DeleteFaces`` and ``DeleteCollection`` are deliberately NOT here. Erasure
    #: runs in its own Lambda with its own role; a request-path role able to delete a
    #: tenant's stored vectors is a blast radius no route in this design needs, and
    #: the one case the attach route must undo — a vector whose DynamoDB transaction
    #: failed — is covered by the sweeper reconciling the collection against the
    #: registry.
    REKOGNITION_TENANT_COLLECTION_WRITE_ACTIONS: tuple[str, ...] = (
        "rekognition:CreateCollection",
        "rekognition:IndexFaces",
    )

    @staticmethod
    def env_value(flag: bool) -> str:
        """Render a flag as its env-var literal (``"true"`` / ``"false"``).

        Exists so no caller writes ``str(flag)``: that yields ``"True"``, and a
        consumer doing ``os.environ[...] == "true"`` would then read every enabled
        flag as disabled — a failure that turns a feature off silently and looks
        like a config problem.
        """
        return IdentityFeatures.TRUE if flag else IdentityFeatures.FALSE

    @staticmethod
    def is_enabled(value: str | None) -> bool:
        """Read an env-var literal back as a bool, case- and whitespace-tolerant.

        Absent reads as **false**. Every flag this module carries is either
        review-gating or biometric-storage-gating, so an unset variable — a Lambda
        that missed the wiring — must fall to the restrictive answer rather than
        to the permissive one.
        """
        return (value or "").strip().lower() == IdentityFeatures.TRUE

    class SSMPaths:
        """SSM parameter paths for the identity feature flags.

        Published once by the Entity Service stack (which owns the identity
        domain) and read by consumers in other stacks and by runtime-provisioned
        node Lambdas, so a flag is never duplicated into a second source of truth.
        """

        @staticmethod
        def _flag(resource_prefix: str, environment: str, block: str, name: str) -> str:
            return f"/{resource_prefix}/{environment}/features/{block}/{name}"

        @staticmethod
        def faces_enabled(resource_prefix: str, environment: str) -> str:
            """SSM path for ``faces.enabled``."""
            return IdentityFeatures.SSMPaths._flag(resource_prefix, environment, "faces", "enabled")

        @staticmethod
        def faces_suggestion_enabled(resource_prefix: str, environment: str) -> str:
            """SSM path for ``faces.suggestion_enabled``."""
            return IdentityFeatures.SSMPaths._flag(
                resource_prefix, environment, "faces", "suggestion-enabled"
            )

        @staticmethod
        def faces_auto_accept_matches(resource_prefix: str, environment: str) -> str:
            """SSM path for ``faces.auto_accept_matches``."""
            return IdentityFeatures.SSMPaths._flag(
                resource_prefix, environment, "faces", "auto-accept-matches"
            )

        @staticmethod
        def faces_enrollment_enabled(resource_prefix: str, environment: str) -> str:
            """SSM path for ``faces.enrollment_enabled``."""
            return IdentityFeatures.SSMPaths._flag(
                resource_prefix, environment, "faces", "enrollment-enabled"
            )

        @staticmethod
        def faces_unattended_identities(resource_prefix: str, environment: str) -> str:
            """SSM path for ``faces.unattended_identities``."""
            return IdentityFeatures.SSMPaths._flag(
                resource_prefix, environment, "faces", "unattended-identities"
            )

        @staticmethod
        def faces_celebrity_naming_enabled(resource_prefix: str, environment: str) -> str:
            """SSM path for ``faces.celebrity_naming_enabled``."""
            return IdentityFeatures.SSMPaths._flag(
                resource_prefix, environment, "faces", "celebrity-naming-enabled"
            )

        @staticmethod
        def shots_enabled(resource_prefix: str, environment: str) -> str:
            """SSM path for ``shots.enabled``."""
            return IdentityFeatures.SSMPaths._flag(resource_prefix, environment, "shots", "enabled")

        @staticmethod
        def onnx_enabled(resource_prefix: str, environment: str) -> str:
            """SSM path for ``onnx.enabled``."""
            return IdentityFeatures.SSMPaths._flag(resource_prefix, environment, "onnx", "enabled")
