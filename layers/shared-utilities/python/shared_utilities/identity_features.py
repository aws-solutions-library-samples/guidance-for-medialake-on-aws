"""Identity feature flags — the runtime reader.

The three configuration blocks (``faces`` / ``shots`` / ``onnx``) are resolved at
synth from ``infra/base-config.json``; the ones that gate a REQUEST rather than a
deployment arrive as Lambda environment variables. This module is the single
reader, so the env-var names and the truthiness convention exist in exactly one
place on the runtime side (``infra/constants/_services/identity_features.py`` is
its synth-side twin and writes the same literals).

Two properties are load-bearing:

**Absent reads as false.** Every flag here gates either biometric storage or
unattended naming. A Lambda that missed the wiring must fall to the restrictive
answer — "a human has to decide", "no vector is stored" — never to the permissive
one. A missing env var is a deployment mistake, and the cost of guessing wrong in
the permissive direction is a stored face vector or a person named by a machine
with nobody asked.

**Only the literal ``"true"`` is true.** Case- and whitespace-tolerant, but
nothing else counts: not ``"1"``, not ``"yes"``, not ``"on"``. A narrow
vocabulary means a typo reads as off, which is again the safe direction.

"""

from __future__ import annotations

import hashlib
import os

__all__ = [
    "ENV_FACES_AUTO_ACCEPT_MATCHES",
    "ENV_FACES_CELEBRITY_NAMING_ENABLED",
    "ENV_FACES_ENABLED",
    "ENV_FACES_ENROLLMENT_ENABLED",
    "ENV_FACES_SUGGESTION_ENABLED",
    "ENV_FACES_UNATTENDED_IDENTITIES",
    "ENV_ONNX_ENABLED",
    "ENV_SHOTS_ENABLED",
    "ENV_VOICES_ENROLLMENT_ENABLED",
    "FACE_CLUSTER_COLLECTION_INFIX",
    "FACE_NODE_PREFIX",
    "IDENTITY_FEATURE_ENV_VARS",
    "MAX_CUSTOM_FACE_INDEXES",
    "REKOGNITION_DETECTION_ACTIONS",
    "REKOGNITION_PIPELINE_ACTIONS",
    "REKOGNITION_TENANT_COLLECTION_READ_ACTIONS",
    "REKOGNITION_TRANSIENT_COLLECTION_ACTIONS",
    "TRANSIENT_HOUR_INFIX",
    "TRANSIENT_RUN_INFIX",
    "TRANSIENT_SCOPED_INFIX",
    "feature_enabled",
    "is_enabled",
    "pipeline_needs_rekognition",
    "tenant_hash8",
]

#: Whether the face-recognition feature is deployed at all.
ENV_FACES_ENABLED = "FACES_ENABLED"

#: Whether ``face-suggest`` runs and a persistent collection is ever READ.
ENV_FACES_SUGGESTION_ENABLED = "FACES_SUGGESTION_ENABLED"

#: Whether a match at or above the auto-accept floor writes ``personId`` directly,
#: or becomes a pre-filled naming review instead.
ENV_FACES_AUTO_ACCEPT_MATCHES = "FACES_AUTO_ACCEPT_MATCHES"

#: The ONE place face-vector storage is decided. Gates the face-attach route and
#: tenant-collection provisioning.
ENV_FACES_ENROLLMENT_ENABLED = "FACES_ENROLLMENT_ENABLED"

#: Custom face indexes per tenant (tenant-face-indexes). Mirrors
#: ``constants.IdentityFeatures.MAX_CUSTOM_FACE_INDEXES`` and
#: ``entities.domain.face_collection.MAX_CUSTOM_FACE_INDEXES``; the parity test in
#: ``infra/tests/stacks/test_entity_service_stack.py`` keeps them equal.
MAX_CUSTOM_FACE_INDEXES = 10

#: Whether a transition may be authorized by a ``policyRef`` (a machine) rather
#: than a ``reviewId`` (a human).
ENV_FACES_UNATTENDED_IDENTITIES = "FACES_UNATTENDED_IDENTITIES"

#: Whether ``RecognizeCelebrities`` is called.
ENV_FACES_CELEBRITY_NAMING_ENABLED = "FACES_CELEBRITY_NAMING_ENABLED"

#: The ONE place voiceprint storage is decided, the voice twin of
#: ``FACES_ENROLLMENT_ENABLED``. Gates ``voice`` evidence on
#: ``POST /entities/{id}/evidence`` and caps a tenant's ``identity.voiceprints``
#: switch: ``persistent`` is refused, and reads as ``hour_only``, while it is off.
ENV_VOICES_ENROLLMENT_ENABLED = "VOICES_ENROLLMENT_ENABLED"

#: Whether shot detection is deployed.
ENV_SHOTS_ENABLED = "SHOTS_ENABLED"

#: Whether the ONNX inference runtime is deployed.
ENV_ONNX_ENABLED = "ONNX_ENABLED"

#: Every flag this module knows about. Exported so a test can assert the synth-side
#: writer and this reader agree on the complete set rather than on a sample.
IDENTITY_FEATURE_ENV_VARS: tuple[str, ...] = (
    ENV_FACES_ENABLED,
    ENV_FACES_SUGGESTION_ENABLED,
    ENV_FACES_AUTO_ACCEPT_MATCHES,
    ENV_FACES_ENROLLMENT_ENABLED,
    ENV_FACES_UNATTENDED_IDENTITIES,
    ENV_FACES_CELEBRITY_NAMING_ENABLED,
    ENV_VOICES_ENROLLMENT_ENABLED,
    ENV_SHOTS_ENABLED,
    ENV_ONNX_ENABLED,
)

_TRUE = "true"

# ---------------------------------------------------------------------------
# Rekognition action sets
# ---------------------------------------------------------------------------
# The RUNTIME copy. ``pipelines.infra.provisioner`` builds the inline grant on
# each per-pipeline role from these; the permissions-boundary CEILING over that
# grant is declared in ``infra/constants/_services/identity_features.py``.
#
# The duplication is forced, not chosen: a CDK synth runs without the Lambda
# layers on its path, so a stack cannot import this module, and a Lambda cannot
# import ``infra``. An infra test asserts the two copies are identical — which
# matters because an action missing from the CEILING silently caps this grant, and
# the resulting AccessDenied names neither file.
#
# Grouped by RESOURCE SCOPE, which is what carries the isolation:

#: Stateless detection. These APIs take an image and return analysis — there is no
#: collection, so there is no resource to scope to and ``*`` is the only
#: expressible form. Kept separate so that ``*`` can never drift onto the
#: collection actions.
#:
#: ``DetectLabels`` is here for ``face-name`` 1.4.0, which asks whether a named face
#: is shown on a screen (a laptop, a television, a monitor) before a scene counts the
#: person as present. Same shape as the other two: image bytes in, analysis out, no
#: collection read or written.
REKOGNITION_DETECTION_ACTIONS: tuple[str, ...] = (
    "rekognition:DetectFaces",
    "rekognition:DetectLabels",
    "rekognition:RecognizeCelebrities",
)

#: Transient per-execution collections used for clustering — the ONLY place a
#: pipeline role may write face vectors. The collection is created and destroyed
#: inside one execution, so vectors there are not persistent biometrics.
#:
#: ``SearchFacesByImage`` belongs here as well as on the tenant read set, and its
#: absence was a real defect: ``face-cluster`` clusters by indexing each single-face
#: crop into the transient collection and then searching that collection WITH AN
#: IMAGE (``_search`` → ``search_faces_by_image``), never by face id. So the action
#: it actually calls was granted only on ``-t-*`` and the run died with
#: ``AccessDeniedException ... SearchFacesByImage on resource:
#: collection/{prefix}-{env}-transient-…``.
#:
#: This does not widen the boundary that matters. A pipeline role already holds
#: ``IndexFaces`` on this namespace, so a read here grants nothing it cannot
#: already write; and ``IndexFaces``/``DeleteFaces`` remain absent from the tenant
#: set, which is the isolation worth enforcing in IAM. The union below already
#: contained ``SearchFacesByImage`` via the tenant read set, so the permissions
#: boundary is unchanged by this addition — only the inline statement's resource
#: scope was wrong.
REKOGNITION_TRANSIENT_COLLECTION_ACTIONS: tuple[str, ...] = (
    "rekognition:CreateCollection",
    "rekognition:DeleteCollection",
    "rekognition:DescribeCollection",
    "rekognition:IndexFaces",
    "rekognition:SearchFaces",
    "rekognition:SearchFacesByImage",
)

#: Tenant collections — READ ONLY, and held by the ENTITY SERVICE API role, not by
#: any pipeline role. ``POST /entities/identify`` matches a
#: probe against every searchable index the caller's tenant owns; ``face-suggest``
#: 1.1.0 calls that route instead of Rekognition. ``IndexFaces`` and ``DeleteFaces``
#: are absent by design: persistent biometric writes are reachable only through the
#: Entity Service's face-attach route, and erasure only through the erasure worker,
#: each under its own CDK-defined role. Kept as a group because the entity stack's
#: grant and its parity test reference it.
REKOGNITION_TENANT_COLLECTION_READ_ACTIONS: tuple[str, ...] = (
    "rekognition:SearchFacesByImage",
    "rekognition:DescribeCollection",
)

#: The union — what a pipeline role containing a face node may do, and therefore
#: exactly what the permissions boundary must permit. Detection plus the transient
#: clustering sandbox; NOT the tenant-collection read, which since face-suggest
#: 1.1.0 no pipeline role holds (the Entity Service searches on the node's behalf).
REKOGNITION_PIPELINE_ACTIONS: frozenset[str] = frozenset(
    REKOGNITION_DETECTION_ACTIONS + REKOGNITION_TRANSIENT_COLLECTION_ACTIONS
)

#: Transient face collections created, registered and deleted by the entities domain
#: (person-faces): ``{prefix}-{env}-ft-{hour|run}-{tenant_hash8}-{k}``. The ``ft-``
#: infix cannot be read as ``t-`` (tenant indexes), ``fc-`` (the face-cluster registry)
#: or ``transient-`` (released ``face-cluster`` versions), and it carries the tenant
#: hash, so the per-pipeline inline policy can name only its own tenant's collections.
#: Mirrored in ``infra/constants/_services/identity_features.py``.
TRANSIENT_SCOPED_INFIX = "ft-"
TRANSIENT_HOUR_INFIX = "ft-hour-"
TRANSIENT_RUN_INFIX = "ft-run-"

#: The tenant's face-cluster registry collection (person-faces):
#: ``{prefix}-{env}-fc-{slug}-{hash8}``. Mirrored in
#: ``infra/constants/_services/identity_features.py``.
FACE_CLUSTER_COLLECTION_INFIX = "fc-"


def tenant_hash8(tenant_id: str) -> str:
    """First 8 hex characters of SHA-256 over the RAW tenant id.

    The one implementation the entities domain (collection ids) and the pipelines
    provisioner (the tenant-scoped transient statement) share, so the id a route
    creates and the resource a pipeline role may touch can never disagree.

    Raises:
        ValueError: on an empty tenant id (an id without a tenant would match every
            tenant's statement).
    """
    if not tenant_id or not tenant_id.strip():
        raise ValueError("a tenant hash requires a tenant id")
    return hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:8]


#: Node-type prefix marking a face-recognition node (``face-detect``,
#: ``face-suggest``, …). A prefix rather than an explicit list because the list of
#: nodes lives in the node catalog; the hyphen is part of the marker so
#: ``faceless`` does not qualify.
FACE_NODE_PREFIX = "face-"


def pipeline_needs_rekognition(node_types: object) -> bool:
    """Whether a pipeline's node set requires the Rekognition grant.

    ``None`` / empty reads as **False**. Withholding on "unknown" is deliberate: a
    caller that cannot name the pipeline's nodes has not established that it needs
    face APIs, and granting them on the strength of not knowing would make the gate
    decorative.
    """
    if not node_types:
        return False
    return any(str(node_type).startswith(FACE_NODE_PREFIX) for node_type in node_types)  # type: ignore[union-attr]


def is_enabled(value: str | None) -> bool:
    """Read a flag literal as a bool. ``None`` and anything but ``"true"`` are false."""
    return (value or "").strip().lower() == _TRUE


def feature_enabled(env_var: str, *, default: bool = False) -> bool:
    """Read an identity feature flag from the environment.

    Args:
        env_var: One of the ``ENV_*`` names in this module.
        default: Returned when the variable is **unset**. Defaults to ``False``,
            and callers should almost never override it — see the module
            docstring on why absent must read as restrictive. The parameter exists
            for the one honest exception: a flag whose off-state is the more
            dangerous one, of which there are currently none.

    Returns:
        Whether the flag is on.
    """
    raw = os.environ.get(env_var)
    if raw is None:
        return default
    return is_enabled(raw)
