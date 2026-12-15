"""The ``ModelPackage`` manifest.

``extensions/models/<model_id>/<version>/manifest.yaml`` declares one self-hosted model
version: what it is (capability, license, pinned source), the closed set of variants it
can be served as, the trusted runtime drivers it is compatible with in preference order,
one image source per ``(image_contract, architecture)``, every weight and artifact pin,
and the reviewed serving code.

Validation is two passes, both pure:

1. :func:`parse_model_package` — the *shape*. Strict (``extra="forbid"``, strict types):
   every pin is checked here, so an unpinned image or revision, a file without a
   SHA-256, a disallowed license, or a ``driver_code`` / ``capabilities`` / ``schema``
   key fails with its own stable code whether or not a registry is at hand.
   ``runtime.drivers[]`` is validated only for shape (ID, range syntax, contract,
   architectures, an object).
2. :func:`validate_against_registry` — each driver reference against the trusted
   registry: the driver exists, its state allows a reference, a registered
   version satisfies the range, ``config`` passes that driver's own JSON schema, the
   driver declares the contract and architectures, and ``images[]`` has a source for
   every ``(image_contract, architecture)`` named.

:func:`load_model_package` runs both. ``docs/api/models-manifests.schema.json`` is
generated from :class:`ModelPackage` (``make gen-schemas``; G11 keeps it current).

Pure Python: no AWS, no I/O.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

from pydantic import ConfigDict, Field, ValidationError, field_validator, model_validator
from pydantic_core import PydanticCustomError

from shared_utilities.models import SourceManifestModel

from .driver_registry import DriverEntry, DriverRegistry, require_reference
from .errors import DriverError, ErrorCode, Issue, ManifestError
from .semver import parse_range

__all__ = [
    "ALLOWED_LICENSES",
    "API_VERSION",
    "FORBIDDEN_KEYS",
    "KIND",
    "PLATFORM_BINDING_OWNERS",
    "DriverRef",
    "ImageSource",
    "ModelPackage",
    "ResolvedDriverRef",
    "ValidatedModelPackage",
    "WeightPin",
    "build_model_package_schema",
    "load_model_package",
    "parse_model_package",
    "validate_against_registry",
]

API_VERSION = "medialake.models/v1"
KIND = "ModelPackage"

#: Licences the platform has determined it may redistribute under (the only copy since
#: the infra model registries were deleted). Widening it is a legal
#: determination, not a code change.
ALLOWED_LICENSES: frozenset[str] = frozenset(
    {
        "Apache-2.0",
        "MIT",
        "BSD-3-Clause",
        "CC-BY-4.0",
        "LicenseRef-SAM",
        "LicenseRef-FLUX-Non-Commercial",
        "LicenseRef-FLUX-1-dev-Non-Commercial",
        "LicenseRef-LTX-2-Community",
        "LicenseRef-MiniMax-H3-Community",
    }
)
License = Literal[
    "Apache-2.0",
    "MIT",
    "BSD-3-Clause",
    "CC-BY-4.0",
    "LicenseRef-SAM",
    "LicenseRef-FLUX-Non-Commercial",
    "LicenseRef-FLUX-1-dev-Non-Commercial",
    "LicenseRef-LTX-2-Community",
    "LicenseRef-MiniMax-H3-Community",
]
#: Licences approved for named repositories only, never for any other model. Meta's SAM
#: License was approved for SAM 3 (2026-11-19) and the FLUX, LTX-2 and MiniMax H3 community licences for
#: their named repositories. None is an open licence, so a package from any other source naming
#: one is refused.
SCOPED_LICENSES: dict[str, frozenset[str]] = {
    "LicenseRef-SAM": frozenset({"facebook/sam3", "unsloth/sam3.1"}),
    "LicenseRef-FLUX-Non-Commercial": frozenset(
        {"black-forest-labs/FLUX.2-dev", "black-forest-labs/FLUX.2-klein-9B"}
    ),
    "LicenseRef-FLUX-1-dev-Non-Commercial": frozenset(
        {
            "black-forest-labs/FLUX.1-dev",
            "InstantX/FLUX.1-dev-Controlnet-Union",
            "Shakker-Labs/FLUX.1-dev-ControlNet-Union-Pro-2.0",
        }
    ),
    "LicenseRef-LTX-2-Community": frozenset(
        {"Lightricks/LTX-2", "Lightricks/LTX-2.5", "Lightricks/LTX-2.5-Diffusers"}
    ),
    "LicenseRef-MiniMax-H3-Community": frozenset(
        {"MiniMaxAI/MiniMax-H3", "lightx2v/Minimax-h3-Turbo"}
    ),
}

#: Keys a package can never carry: it references a trusted driver; it never
#: brings driver code, a driver schema or a capability override.
FORBIDDEN_KEYS: frozenset[str] = frozenset({"driver_code", "capabilities", "schema"})

#: ``platform_binding`` value → the only ``model_id`` and driver allowed to declare it.
PLATFORM_BINDING_OWNERS: dict[str, tuple[str, str]] = {
    "search-intent-router": ("qwen25-05b-search-intent", "lambda-container"),
}

Capability = Literal[
    "transcribe",
    "audio",
    "embed",
    "decide",
    "image",
    "video",
    "text",
    "vision",
    "segment",
    "upscale",
]
Architecture = Literal["amd64", "arm64"]

_SLUG = r"^[a-z0-9][a-z0-9]*(?:[-.][a-z0-9]+)*$"
_SEMVER = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$"
_SHA256 = r"^[0-9a-f]{64}$"
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_IMAGE_REF = r"^extensions/images/[a-z0-9][a-z0-9-]*/(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$"
_IMAGE_URI = r"^[^\s@]+@sha256:[0-9a-f]{64}$"
_HF_HOSTS = frozenset({"huggingface.co", "www.huggingface.co"})

Sha256 = Annotated[str, Field(pattern=_SHA256, description="64 lower-case hex characters")]


class _Strict(SourceManifestModel):
    model_config = ConfigDict(strict=True)


def _relative_path(value: str) -> str:
    """A normalized loader-visible relative path: no root, no ``.``/``..``, no empty segment."""
    if not value or value.startswith("/") or "\\" in value:
        raise PydanticCustomError("path_invalid", "must be a normalized relative path")
    if any(seg in ("", ".", "..") for seg in value.split("/")):
        raise PydanticCustomError("path_invalid", "must be a normalized relative path")
    return value


def _hf_revision(url: str) -> tuple[str, str] | None:
    """``(repo, revision)`` of a Hub ``resolve`` URL, else ``None``."""
    parsed = urlparse(url)
    if parsed.hostname not in _HF_HOSTS:
        return None
    parts = parsed.path.strip("/").split("/")
    if "resolve" not in parts:
        return None
    i = parts.index("resolve")
    if i + 1 >= len(parts):
        return "/".join(parts[:i]), ""
    return "/".join(parts[:i]), parts[i + 1]


# ---------------------------------------------------------------------------
# metadata
# ---------------------------------------------------------------------------


class PackageSource(_Strict):
    """A Hub repository at a full commit: the weights' origin for Hub-derived models."""

    type: Literal["huggingface"]
    repo: str = Field(pattern=r"^[A-Za-z0-9][\w.-]*/[\w.-]+$")
    revision: str = Field(description="Full 40-hex commit; never a branch or tag")

    @field_validator("revision")
    @classmethod
    def _pinned(cls, value: str) -> str:
        if not _COMMIT.match(value):
            raise PydanticCustomError(
                "revision_unpinned", "revision must be a full 40-hex commit, not a branch or tag"
            )
        return value


class FirstPartySource(_Strict):
    """Built from this repository only (the echo stubs): no upstream model to pin."""

    type: Literal["first-party"]

    @property
    def revision(self) -> None:
        return None


class HttpsSource(_Strict):
    """A non-Hub upstream (a publisher's download host). Each weight still pins its file."""

    type: Literal["https"]
    url: str = Field(pattern=r"^https://\S+$", description="Where the published weights live")

    @property
    def revision(self) -> None:
        return None


Source = Annotated[PackageSource | FirstPartySource | HttpsSource, Field(discriminator="type")]


class PackageMetadata(_Strict):
    model_id: str = Field(pattern=_SLUG, description="== the artifact directory (G5)")
    version: str = Field(
        description="x.y.z == the version directory (G5); a generated Hub package's is its commit"
    )
    name: str = Field(min_length=1, description="Display name; README H1 (G7)")
    description: str = Field(min_length=1, max_length=200, description="Label, ≤ 200 chars (G7)")
    capability: Capability
    license: License = Field(description="SPDX id from ALLOWED_LICENSES (R2.3)")
    source: Source

    @model_validator(mode="after")
    def _scoped_license(self) -> PackageMetadata:
        repos = SCOPED_LICENSES.get(self.license)
        if repos is None:
            return self
        repo = getattr(self.source, "repo", None)
        if repo not in repos:
            raise PydanticCustomError(
                "license_scoped",
                f"license {self.license} is approved only for {sorted(repos)}, not {repo or self.source.type}",
            )
        return self

    @model_validator(mode="after")
    def _version_form(self) -> PackageMetadata:
        # A shipped package is semver. A package generated for a Hub import is
        # versioned by the commit it pins: its Version is that commit.
        if re.match(_SEMVER, self.version):
            return self
        if isinstance(self.source, PackageSource) and self.version == self.source.revision:
            return self
        raise PydanticCustomError(
            "version_invalid", "version must be x.y.z, or the source commit of a Hub package"
        )


# ---------------------------------------------------------------------------
# spec.runtime
# ---------------------------------------------------------------------------


class DriverRef(_Strict):
    """A reference to a trusted registry driver. No driver code or schema."""

    driver: str = Field(pattern=_SLUG)
    driver_version: str = Field(description="Exact x.y.z or comparators, e.g. '>=1.0.0 <2.0.0'")
    image_contract: str = Field(pattern=_SLUG)
    architectures: list[Architecture] = Field(min_length=1)
    config: dict[str, Any] = Field(description="Validated against the driver's config schema")

    @field_validator("driver_version")
    @classmethod
    def _range(cls, value: str) -> str:
        try:
            parse_range(value)
        except ValueError as exc:
            raise PydanticCustomError("range_invalid", str(exc)) from exc
        return value

    @field_validator("architectures")
    @classmethod
    def _unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise PydanticCustomError("duplicate", "architectures must be unique")
        return value


class RuntimeSpec(_Strict):
    drivers: list[DriverRef] = Field(min_length=1, description="Preference order")


# ---------------------------------------------------------------------------
# spec.images / weights / serving_code
# ---------------------------------------------------------------------------


class ImageSource(_Strict):
    """One image per ``(contract, architecture)``: a versioned in-repo image or a digest."""

    contract: str = Field(pattern=_SLUG)
    architecture: Architecture
    ref: str | None = Field(default=None, pattern=_IMAGE_REF)
    uri: str | None = Field(default=None, pattern=_IMAGE_URI)

    @model_validator(mode="after")
    def _exactly_one(self) -> ImageSource:
        if (self.ref is None) == (self.uri is None):
            raise PydanticCustomError(
                "image_unpinned",
                "an image source needs exactly one of ref (extensions/images/<id>/<x.y.z>) "
                "or uri (<repo>@sha256:<digest>)",
            )
        return self


class HttpsUpstream(_Strict):
    type: Literal["https"]
    url: str = Field(pattern=r"^https://\S+$")

    @field_validator("url")
    @classmethod
    def _hub_pinned(cls, value: str) -> str:
        hub = _hf_revision(value)
        if hub is not None and not _COMMIT.match(hub[1]):
            raise PydanticCustomError(
                "revision_unpinned", "a Hub resolve URL must name a full 40-hex commit"
            )
        return value


class S3Upstream(_Strict):
    type: Literal["s3"]
    url: str = Field(pattern=r"^s3://[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]/\S+$")
    version_id: str = Field(min_length=1, description="S3 object version; the S3 revision pin")


DirectUpstream = Annotated[HttpsUpstream | S3Upstream, Field(discriminator="type")]


class ExportSource(_Strict):
    path: str
    upstream: DirectUpstream
    sha256: Sha256

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return _relative_path(value)


class ExportUpstream(_Strict):
    type: Literal["export"]
    recipe: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*@\d+$", description="<recipe>@<version>")
    sources: list[ExportSource] = Field(min_length=1)


Upstream = Annotated[HttpsUpstream | S3Upstream | ExportUpstream, Field(discriminator="type")]


class WeightPin(_Strict):
    path: str = Field(description="Normalized loader-visible path under the bundle root")
    upstream: Upstream
    member: str = Field(default="", description="Archive or export member; '' for a direct file")
    sha256: Sha256
    size: int | None = Field(default=None, gt=0)

    @field_validator("path")
    @classmethod
    def _path(cls, value: str) -> str:
        return _relative_path(value)

    @model_validator(mode="after")
    def _export_member(self) -> WeightPin:
        if isinstance(self.upstream, ExportUpstream) and not self.member:
            raise PydanticCustomError("member_missing", "an export pin names its output member")
        return self


class ServingCodeFile(_Strict):
    file: str
    sha256: Sha256

    @field_validator("file")
    @classmethod
    def _file(cls, value: str) -> str:
        return _relative_path(value)


# ---------------------------------------------------------------------------
# spec descriptive blocks
# ---------------------------------------------------------------------------


class SpeechSpec(_Strict):
    segment_timestamps: bool
    word_timestamps: bool
    diarization: Literal["none", "native", "separate"]
    max_speakers: int | None = Field(default=None, gt=0)
    languages: list[str] = Field(min_length=1)
    max_single_pass_seconds: int | None = Field(default=None, gt=0)


class EmbeddingSpec(_Strict):
    """The ONNX graph contract of an embedding model (the serving image reads it)."""

    input_name: str = Field(min_length=1)
    #: ``null`` is a dynamic dimension (the batch).
    input_shape: list[int | None] = Field(min_length=1)
    output_name: str = Field(min_length=1)
    output_dim: int = Field(gt=0)


class VisionSpec(_Strict):
    """The ONNX graph contract of a vision model (``onnx-vision`` reads it).

    ``image-classification`` reads ``logits`` [batch, labels]; ``object-detection`` reads
    ``logits`` [batch, queries, labels] and ``pred_boxes`` [batch, queries, 4] (centre x,
    centre y, width, height, normalized). Labels come from the bundle's ``config.json``
    ``id2label``, and the preprocessing from its ``preprocessor_config.json``.
    """

    task: Literal["image-classification", "object-detection"]
    input_name: str = Field(min_length=1)
    output_names: list[str] = Field(min_length=1, max_length=2)
    num_labels: int = Field(gt=0, le=100_000)


class SegmentationSpec(_Strict):
    """The segmentation contract of a Segment Anything model (``sam-serving`` serves it).

    ``image-segmentation`` returns a mask per instance in one image. ``family`` is ``sam2``
    (objects a box or points mark, or everything with no prompt) or ``sam3`` (every instance of
    a text or box concept); ``prompts`` are the prompt kinds it accepts (``auto``: none).
    """

    task: Literal["image-segmentation"]
    family: Literal["sam2", "sam3"]
    prompts: list[Literal["text", "box", "point", "auto"]] = Field(min_length=1)
    max_instances: int = Field(gt=0, le=100)


class UpscaleSpec(_Strict):
    """The super-resolution contract of a SeedVR2 model (``seedvr-serving`` serves it).

    ``video-upscale`` takes an MP4 and returns an MP4 at a larger size and the same frame
    rate, with the input's audio when it has any; ``image-upscale`` takes an image and returns a PNG. ``max_frames`` is the longest
    clip and ``max_scale`` the largest enlargement factor the container accepts.
    """

    family: Literal["seedvr2"]
    tasks: list[Literal["video-upscale", "image-upscale"]] = Field(min_length=1)
    max_frames: int = Field(gt=0, le=10_000)
    max_scale: int = Field(gt=0, le=16)


class LimitsSpec(_Strict):
    max_input_duration_seconds: int | None = Field(default=None, gt=0)


class BillingSpec(_Strict):
    basis: Literal["instance_hour", "invocation_duration"]


class TextGenerationSpec(_Strict):
    """The chat contract of a text-generation model (``vllm-serving`` serves it).

    ``context_length`` is the model's own ``max_position_embeddings``; the engine is started with
    at most ``max_model_len`` of it so the KV cache fits beside the weights on one GPU.
    ``max_output_tokens`` bounds one answer.
    """

    context_length: int = Field(gt=0, le=10_000_000)
    max_model_len: int = Field(gt=0, le=10_000_000)
    max_output_tokens: int = Field(gt=0, le=1_000_000)

    @model_validator(mode="after")
    def _bounds(self) -> TextGenerationSpec:
        if self.max_model_len > self.context_length:
            raise PydanticCustomError(
                "text_bounds", "max_model_len exceeds the model's context_length"
            )
        if self.max_output_tokens >= self.max_model_len:
            raise PydanticCustomError(
                "text_bounds", "max_output_tokens leaves no room for the prompt"
            )
        return self


class PackageSpec(_Strict):
    variants: list[str] = Field(min_length=1, description="Closed set; the first is the default")
    runtime: RuntimeSpec
    images: list[ImageSource] = Field(min_length=1)
    weights: list[WeightPin] = Field(default_factory=list)
    serving_code: list[ServingCodeFile] = Field(default_factory=list)
    reuses_outputs_from: list[str] = Field(default_factory=list)
    speech: SpeechSpec | None = None
    embedding: EmbeddingSpec | None = None
    vision: VisionSpec | None = None
    text: TextGenerationSpec | None = None
    segmentation: SegmentationSpec | None = None
    upscale: UpscaleSpec | None = None
    limits: LimitsSpec | None = None
    billing: BillingSpec
    #: Closed first-party value reserving a deterministic name CDK knows.
    platform_binding: Literal["search-intent-router"] | None = None

    @field_validator("variants")
    @classmethod
    def _variants(cls, value: list[str]) -> list[str]:
        for v in value:
            if not re.match(_SLUG, v):
                raise PydanticCustomError("variant_invalid", f"variant {v!r} is not a slug")
        if len(set(value)) != len(value):
            raise PydanticCustomError("duplicate", "variants must be unique")
        return value

    @field_validator("reuses_outputs_from")
    @classmethod
    def _reuses(cls, value: list[str]) -> list[str]:
        for v in value:
            if not re.match(_SLUG, v):
                raise PydanticCustomError("model_id_invalid", f"{v!r} is not a model id")
        return value

    @model_validator(mode="after")
    def _uniqueness(self) -> PackageSpec:
        def dupes(keys: list[Any]) -> list[Any]:
            return sorted({k for k in keys if keys.count(k) > 1}, key=str)

        if d := dupes([(i.contract, i.architecture) for i in self.images]):
            raise PydanticCustomError("duplicate", f"two image sources for {d}")
        if d := dupes([w.path for w in self.weights]):
            raise PydanticCustomError("duplicate", f"weight path(s) pinned twice: {d}")
        if d := dupes([(r.driver, r.image_contract) for r in self.runtime.drivers]):
            raise PydanticCustomError("duplicate", f"driver entries repeated: {d}")
        if d := dupes([s.file for s in self.serving_code]):
            raise PydanticCustomError("duplicate", f"serving code listed twice: {d}")
        staged = {w.path: w.sha256 for w in self.weights}
        for code in self.serving_code:
            if code.file in staged and staged[code.file] != code.sha256:
                raise PydanticCustomError(
                    "sha256_mismatch",
                    f"serving code {code.file} is reviewed at a different SHA-256 than its weight pin",
                )
        return self


class ModelPackage(_Strict):
    """``extensions/models/<model_id>/<version>/manifest.yaml``."""

    api_version: Literal["medialake.models/v1"]
    kind: Literal["ModelPackage"]
    metadata: PackageMetadata
    spec: PackageSpec

    @model_validator(mode="after")
    def _cross_checks(self) -> ModelPackage:
        source = self.metadata.source
        for pin in self.spec.weights if isinstance(source, PackageSource) else ():
            urls = (
                [s.upstream for s in pin.upstream.sources]
                if isinstance(pin.upstream, ExportUpstream)
                else [pin.upstream]
            )
            for up in urls:
                hub = _hf_revision(up.url) if isinstance(up, HttpsUpstream) else None
                if hub and hub[0] == source.repo and hub[1] != source.revision:
                    raise PydanticCustomError(
                        "revision_unpinned",
                        f"{pin.path} resolves {source.repo} at {hub[1]}, not metadata.source.revision",
                    )
        binding = self.spec.platform_binding
        if binding is not None:
            owner, driver = PLATFORM_BINDING_OWNERS[binding]
            if self.metadata.model_id != owner:
                raise PydanticCustomError(
                    "platform_binding_refused",
                    f"platform_binding {binding!r} is reserved for model {owner!r}",
                )
            if driver not in {r.driver for r in self.spec.runtime.drivers}:
                raise PydanticCustomError(
                    "platform_binding_refused",
                    f"platform_binding {binding!r} needs a {driver} driver entry",
                )
        return self

    @property
    def default_variant(self) -> str:
        return self.spec.variants[0]


# ---------------------------------------------------------------------------
# Pass 1 — shape
# ---------------------------------------------------------------------------

#: Pydantic error type → stable code. Checked before the field-name fallback.
_TYPE_CODES: dict[str, ErrorCode] = {
    "revision_unpinned": ErrorCode.REVISION_UNPINNED,
    "image_unpinned": ErrorCode.IMAGE_UNPINNED,
    "platform_binding_refused": ErrorCode.PLATFORM_BINDING_REFUSED,
}
#: The failing field's name → stable code (a missing or malformed pin).
_FIELD_CODES: dict[str, ErrorCode] = {
    "sha256": ErrorCode.SHA256_MISSING,
    "revision": ErrorCode.REVISION_UNPINNED,
    "version_id": ErrorCode.REVISION_UNPINNED,
    "ref": ErrorCode.IMAGE_UNPINNED,
    "uri": ErrorCode.IMAGE_UNPINNED,
    "license": ErrorCode.LICENSE_DISALLOWED,
}


def _forbidden_keys(node: Any, loc: str = "") -> list[Issue]:
    found: list[Issue] = []
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{loc}.{key}" if loc else str(key)
            if key in FORBIDDEN_KEYS:
                found.append(
                    Issue(
                        ErrorCode.MANIFEST_FORBIDDEN_KEY,
                        here,
                        f"a package cannot carry {key!r}; it references a trusted driver",
                    )
                )
            found.extend(_forbidden_keys(value, here))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            found.extend(_forbidden_keys(value, f"{loc}.{i}"))
    return found


def _issue_from_pydantic(err: Any) -> Issue:
    loc_parts = [str(p) for p in err.get("loc", ())]
    loc = ".".join(loc_parts)
    etype = err.get("type", "")
    if etype in _TYPE_CODES:
        code = _TYPE_CODES[etype]
    elif etype == "extra_forbidden":
        return Issue(ErrorCode.MANIFEST_INVALID, loc, f"unknown key {loc_parts[-1]!r}")
    else:
        # Only the failing leaf counts: a pin field that is missing or malformed.
        leaf = loc_parts[-1] if loc_parts else ""
        code = _FIELD_CODES.get(leaf, ErrorCode.MANIFEST_INVALID)
    return Issue(code, loc, str(err.get("msg", "invalid")))


def parse_model_package(data: Any) -> ModelPackage:
    """Shape-validate a manifest mapping. Raises :class:`ManifestError` with every issue."""
    forbidden = _forbidden_keys(data)
    try:
        package = ModelPackage.model_validate(data)
    except ValidationError as exc:
        issues = forbidden + [
            i
            for i in (_issue_from_pydantic(e) for e in exc.errors())
            # the forbidden-key scan already named these, with a better code
            if not (i.code is ErrorCode.MANIFEST_INVALID and i.loc in {f.loc for f in forbidden})
        ]
        raise ManifestError(issues) from exc
    if forbidden:  # e.g. inside a driver ``config`` object, which is a free mapping here
        raise ManifestError(forbidden)
    return package


# ---------------------------------------------------------------------------
# Pass 2 — against the trusted registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedDriverRef:
    """A driver entry resolved to the exact registry version a Deployment records."""

    index: int
    ref: DriverRef
    entry: DriverEntry

    @property
    def image_keys(self) -> tuple[tuple[str, str], ...]:
        return tuple((self.ref.image_contract, arch) for arch in self.ref.architectures)


@dataclass(frozen=True)
class ValidatedModelPackage:
    package: ModelPackage
    drivers: tuple[ResolvedDriverRef, ...]


def validate_against_registry(
    package: ModelPackage, registry: DriverRegistry
) -> tuple[ResolvedDriverRef, ...]:
    """Check every ``runtime.drivers[]`` entry against ``registry``."""
    issues: list[Issue] = []
    resolved: list[ResolvedDriverRef] = []
    images = {(i.contract, i.architecture) for i in package.spec.images}
    used: set[tuple[str, str]] = set()

    for index, ref in enumerate(package.spec.runtime.drivers):
        base = f"spec.runtime.drivers.{index}"
        try:
            entry = registry.resolve(ref.driver, ref.driver_version)
            require_reference(entry)
        except DriverError as exc:
            field = (
                "driver_version" if exc.code is ErrorCode.DRIVER_VERSION_UNSATISFIED else "driver"
            )
            issues.append(Issue(exc.code, f"{base}.{field}", exc.message))
            continue

        decl = entry.contract(ref.image_contract)
        if decl is None:
            issues.append(
                Issue(
                    ErrorCode.IMAGE_CONTRACT_MISMATCH,
                    f"{base}.image_contract",
                    f"{entry.label} does not declare image contract {ref.image_contract!r} "
                    f"(declares {[c.contract for c in entry.image_contracts]})",
                )
            )
        else:
            extra = [a for a in ref.architectures if a not in decl.architectures]
            if extra:
                issues.append(
                    Issue(
                        ErrorCode.IMAGE_CONTRACT_MISMATCH,
                        f"{base}.architectures",
                        f"{entry.label} {decl.contract} does not declare {extra}",
                    )
                )

        for message in registry.validate_config(entry, ref.config):
            path, _, why = message.partition(": ")
            loc = f"{base}.config" + ("" if path == "<config>" else f".{path}")
            issues.append(Issue(ErrorCode.DRIVER_CONFIG_INVALID, loc, why))
        config_arch = ref.config.get("architecture")
        if isinstance(config_arch, str) and config_arch not in ref.architectures:
            issues.append(
                Issue(
                    ErrorCode.IMAGE_CONTRACT_MISMATCH,
                    f"{base}.config.architecture",
                    f"{config_arch!r} is not one of this entry's architectures",
                )
            )

        for arch in ref.architectures:
            key = (ref.image_contract, arch)
            used.add(key)
            if key not in images:
                issues.append(
                    Issue(
                        ErrorCode.IMAGE_CONTRACT_MISMATCH,
                        f"{base}.architectures",
                        f"no spec.images source for ({ref.image_contract}, {arch})",
                    )
                )
        resolved.append(ResolvedDriverRef(index=index, ref=ref, entry=entry))

    for i, image in enumerate(package.spec.images):
        if (image.contract, image.architecture) not in used:
            issues.append(
                Issue(
                    ErrorCode.IMAGE_CONTRACT_MISMATCH,
                    f"spec.images.{i}",
                    f"no driver entry uses ({image.contract}, {image.architecture})",
                )
            )
    if issues:
        raise ManifestError(issues)
    return tuple(resolved)


def load_model_package(data: Any, registry: DriverRegistry) -> ValidatedModelPackage:
    """Both passes. What CI (G21) and the import path call."""
    package = parse_model_package(data)
    return ValidatedModelPackage(package, validate_against_registry(package, registry))


def build_model_package_schema() -> dict[str, Any]:
    """JSON Schema for ``docs/api/models-manifests.schema.json`` (G11 keeps it current)."""
    return ModelPackage.model_json_schema()
