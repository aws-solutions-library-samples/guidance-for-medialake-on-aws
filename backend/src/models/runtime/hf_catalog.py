"""The Hugging Face catalog file.

``extensions/models/huggingface-catalog.yaml`` is the source. This module defines its schema
and renders the parts the Models Service reads (``recommended_downstream``, ``downstreams``
and ``remote``) to ``backend/src/models/domain/huggingface-catalog.generated.json``. The
service bundles that JSON with esbuild, and extlint gate G22 fails when it is stale.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .test_sets import TrustEvidence

CATALOG_RELATIVE_PATH = Path("extensions/models/huggingface-catalog.yaml")
GENERATED_RELATIVE_PATH = Path("backend/src/models/domain/huggingface-catalog.generated.json")

#: The first release's tasks.
REMOTE_TASKS = (
    "text-to-image",
    "image-to-image",
    "text-to-video",
    "image-to-video",
    "automatic-speech-recognition",
    "text-to-speech",
)
#: The task groups the recommendation is stated in.
TASK_GROUPS = {
    "images": ("text-to-image", "image-to-image"),
    "video": ("text-to-video", "image-to-video"),
    "speech": ("automatic-speech-recognition", "text-to-speech"),
}

_DOWNSTREAM_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
#: SPDX ids the reviewed remote list may carry: permissive, commercial use allowed.
REMOTE_LICENSES = frozenset({"Apache-2.0", "MIT", "BSD-3-Clause", "BSD-2-Clause", "OpenRAIL-M"})


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Recommended(_Strict):
    version: int = Field(ge=1)
    images: list[str]
    video: list[str]
    speech: list[str]


class Downstream(_Strict):
    company: str = Field(min_length=1)
    trains_on_input: Literal["true", "false", "unknown"]
    retention: str = Field(min_length=1)
    sources: list[str] = Field(min_length=1)
    reviewed_at: date

    @field_validator("sources")
    @classmethod
    def _https_sources(cls, sources: list[str]) -> list[str]:
        for s in sources:
            if not s.startswith("https://"):
                raise ValueError(f"source {s!r} is not an https URL")
        return sources


class RemoteModel(_Strict):
    repo: str
    task: Literal[
        "text-to-image",
        "image-to-image",
        "text-to-video",
        "image-to-video",
        "automatic-speech-recognition",
        "text-to-speech",
    ]
    license: str
    trust: Literal["tested", "reviewed"]
    reviewed_at: date
    #: Required for ``tested``: the run, through the named downstream provider.
    trust_evidence: TrustEvidence | None = None

    @model_validator(mode="after")
    def _tested(self) -> RemoteModel:
        if self.trust == "tested" and self.trust_evidence is None:
            raise ValueError(f"{self.repo}: a tested entry needs trust_evidence")
        return self

    @field_validator("repo")
    @classmethod
    def _repo_form(cls, repo: str) -> str:
        # No ':' suffix: a provider or policy suffix would let the router pick.
        if not _REPO.fullmatch(repo):
            raise ValueError(f"{repo!r} is not a Hub repository id (owner/name)")
        return repo

    @field_validator("license")
    @classmethod
    def _permissive(cls, value: str) -> str:
        if value not in REMOTE_LICENSES:
            raise ValueError(
                f"license {value!r} is not in the reviewed remote set {sorted(REMOTE_LICENSES)}"
            )
        return value


#: Track C serving profiles with an implementation; later profiles join as they land.
IMPORT_PROFILES = (
    "diffusers-async",
    "diffusers-video-async",
    "tei-async",
    "onnx-asr-lambda",
    "onnx-vision-lambda",
    "vllm-async",
    "sam-async",
    "seedvr-async",
)
#: The tasks each import profile serves.
PROFILE_TASKS = {
    "diffusers-async": ("text-to-image", "image-to-image"),
    "diffusers-video-async": ("text-to-video", "image-to-video"),
    "tei-async": ("feature-extraction", "sentence-similarity"),
    "onnx-asr-lambda": ("automatic-speech-recognition",),
    "onnx-vision-lambda": ("image-classification", "object-detection"),
    "vllm-async": ("text-generation",),
    "sam-async": ("mask-generation",),
    "seedvr-async": ("video-to-video",),
}
#: Must equal ``manifest.ALLOWED_LICENSES`` and ``hub_vetting.ALLOWED_LICENSES``.
IMPORT_LICENSES = frozenset(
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
#: Must equal ``manifest.SCOPED_LICENSES``: a licence approved for named repositories only.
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
_COMMIT = re.compile(r"^[0-9a-f]{40}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_VARIANT = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")


class LicenseOverride(_Strict):
    """A reviewed decision for a Hub ``other`` license; catalog entries only."""

    license_name: str = Field(min_length=1)
    decision: str = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    mr: str = Field(min_length=1)


class ScanReview(_Strict):
    """A reviewed decision to import a repository the Hub has not finished scanning.

    Only for publishers in ``SCAN_REVIEW_OWNERS``, and vetting still requires every staged file
    to be safetensors or data; catalog entries only, never an admin import.
    """

    decision: str = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    mr: str = Field(min_length=1)


#: Must equal ``hub_vetting.SCAN_REVIEW_OWNERS``.
SCAN_REVIEW_OWNERS = frozenset(
    {
        "facebook",
        "Qwen",
        "Wan-AI",
        "InstantX",
        "Shakker-Labs",
        "lightx2v",
        "black-forest-labs",
        "Lightricks",
    }
)


class ImportFile(_Strict):
    """One selected file: SHA-256 always, the blob SHA-1 for non-LFS files."""

    file: str = Field(min_length=1)
    sha256: str
    size: int = Field(ge=0)
    lfs: bool
    git_sha1: str | None = None

    @model_validator(mode="after")
    def _hashes(self) -> ImportFile:
        if not _SHA256.fullmatch(self.sha256):
            raise ValueError(f"{self.file}: sha256 must be 64 lowercase hex characters")
        if self.lfs and self.git_sha1 is not None:
            raise ValueError(f"{self.file}: an LFS file is verified by sha256 only")
        if not self.lfs and not (self.git_sha1 and re.fullmatch(r"[0-9a-f]{40}", self.git_sha1)):
            raise ValueError(f"{self.file}: a non-LFS file needs its git_sha1 (blobId)")
        if self.file.startswith("/") or ".." in self.file.split("/") or "\\" in self.file:
            raise ValueError(f"{self.file}: not a normalized relative path")
        return self


#: What a companion may be, by its ``mount`` folder. Must equal
#: ``hub_vetting.COMPANION_PROFILES``: ``controlnet`` is a diffusers ControlNet, ``lora`` a
#: MiniMax-H3 LoRA adapter.
COMPANION_MOUNTS = ("controlnet", "lora")
#: The profiles whose model serves each companion kind (``hf-diffusers-serving`` loads
#: ``controlnet/`` for Flux and ``lora/`` for MiniMax-H3).
COMPANION_PROFILES_FOR: dict[str, frozenset[str]] = {
    "controlnet": frozenset({"diffusers-async"}),
    "lora": frozenset({"diffusers-video-async"}),
}


class Companion(_Strict):
    """A second Hub repository staged beside the entry's model and served as part of it.

    One catalog entry stays one installable model: the base repository's files and each
    companion's files are pinned in the entry, vetted repository by repository, and staged into
    one bundle (the companion's under ``<mount>/``). Example: FLUX.1-dev plus a ControlNet.
    """

    repo: str
    revision: str
    mount: Literal["controlnet", "lora"]
    license: str
    license_override: LicenseOverride | None = None
    scan_review: ScanReview | None = None
    files: list[ImportFile] = Field(min_length=1)

    @model_validator(mode="after")
    def _rules(self) -> Companion:
        if not _REPO.fullmatch(self.repo) or ".." in self.repo or "--" in self.repo:
            raise ValueError(f"companion {self.repo!r} is not a Hub repository id (owner/name)")
        if not _COMMIT.fullmatch(self.revision):
            raise ValueError(f"{self.repo}: revision must be a full 40-character commit SHA")
        if self.license not in IMPORT_LICENSES:
            raise ValueError(
                f"{self.repo}: license {self.license!r} is not in {sorted(IMPORT_LICENSES)}"
            )
        scoped = SCOPED_LICENSES.get(self.license)
        if scoped is not None and self.repo not in scoped:
            raise ValueError(
                f"{self.repo}: license {self.license} is approved only for {sorted(scoped)}"
            )
        if self.scan_review is not None and self.repo.split("/")[0] not in SCAN_REVIEW_OWNERS:
            raise ValueError(
                f"{self.repo}: a scan_review is allowed only for {sorted(SCAN_REVIEW_OWNERS)}"
            )
        names = [f.file for f in self.files]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.repo}: a file is listed twice")
        return self


class ImportModel(_Strict):
    """A Hub model installable in-account."""

    repo: str
    revision: str
    task: Literal[
        "text-to-image",
        "image-to-image",
        "text-to-video",
        "image-to-video",
        "automatic-speech-recognition",
        "feature-extraction",
        "sentence-similarity",
        "image-classification",
        "object-detection",
        "text-generation",
        "mask-generation",
        "video-to-video",
    ]
    profile: str
    variant: str = "default"
    license: str
    license_override: LicenseOverride | None = None
    scan_review: ScanReview | None = None
    trust: Literal["tested", "reviewed"]
    reviewed_at: date
    #: Required for ``tested``; G22 checks it against its test set.
    trust_evidence: TrustEvidence | None = None
    files: list[ImportFile] = Field(min_length=1)
    #: Further repositories installed with this one (see :class:`Companion`).
    companions: list[Companion] = Field(default_factory=list)

    @property
    def all_files(self) -> list[ImportFile]:
        """The base's files, then each companion's (names are relative to their own repository)."""
        return [*self.files, *(f for c in self.companions for f in c.files)]

    @model_validator(mode="after")
    def _rules(self) -> ImportModel:
        if not _REPO.fullmatch(self.repo) or ".." in self.repo or "--" in self.repo:
            raise ValueError(f"{self.repo!r} is not a Hub repository id (owner/name)")
        if not _COMMIT.fullmatch(self.revision):
            raise ValueError(f"{self.repo}: revision must be a full 40-character commit SHA")
        if self.profile not in IMPORT_PROFILES:
            raise ValueError(
                f"{self.repo}: profile {self.profile!r} is not one of {list(IMPORT_PROFILES)}"
            )
        if self.task not in PROFILE_TASKS[self.profile]:
            raise ValueError(f"{self.repo}: profile {self.profile} does not serve {self.task}")
        if not _VARIANT.fullmatch(self.variant):
            raise ValueError(f"{self.repo}: variant {self.variant!r} is not a lowercase id")
        if self.license not in IMPORT_LICENSES:
            raise ValueError(
                f"{self.repo}: license {self.license!r} is not in {sorted(IMPORT_LICENSES)}"
            )
        scoped = SCOPED_LICENSES.get(self.license)
        if scoped is not None and self.repo not in scoped:
            raise ValueError(
                f"{self.repo}: license {self.license} is approved only for {sorted(scoped)}"
            )
        if self.scan_review is not None and self.repo.split("/")[0] not in SCAN_REVIEW_OWNERS:
            raise ValueError(
                f"{self.repo}: a scan_review is allowed only for {sorted(SCAN_REVIEW_OWNERS)}"
            )
        if self.trust == "tested" and not self.trust_evidence:
            raise ValueError(f"{self.repo}: a tested entry needs trust_evidence")
        names = [f.file for f in self.files]
        if len(set(names)) != len(names):
            raise ValueError(f"{self.repo}: a file is listed twice")
        if self.companions:
            for c in self.companions:
                if self.profile not in COMPANION_PROFILES_FOR[c.mount]:
                    raise ValueError(
                        f"{self.repo}: profile {self.profile} takes no companions of kind {c.mount}"
                    )
            mounts = [c.mount for c in self.companions]
            if len(set(mounts)) != len(mounts):
                raise ValueError(f"{self.repo}: a companion mount is used twice")
            for c in self.companions:
                if c.license != self.license:
                    raise ValueError(
                        f"{self.repo}: companion {c.repo} is {c.license}, the model {self.license}"
                    )
                if c.repo == self.repo:
                    raise ValueError(f"{self.repo}: a companion cannot be the model itself")
                if any(n == c.mount or n.startswith(f"{c.mount}/") for n in names):
                    raise ValueError(f"{self.repo}: a file collides with the {c.mount}/ folder")
        return self


class HuggingFaceCatalog(_Strict):
    api_version: Literal["medialake.huggingface-catalog/v1"]
    recommended_downstream: Recommended
    downstreams: dict[str, Downstream]
    remote: list[RemoteModel]
    #: Track C: models installable in-account. Cross-checked against the committed
    #: Hub snapshots by extlint gate G22, never against the live Hub.
    import_: list[ImportModel] = Field(default_factory=list, alias="import")

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_validator(mode="after")
    def _consistent(self) -> HuggingFaceCatalog:
        for d in self.downstreams:
            if not _DOWNSTREAM_ID.fullmatch(d):
                raise ValueError(f"downstream id {d!r} is not a Hub provider id")
        rec = self.recommended_downstream
        for group in ("images", "video", "speech"):
            for d in getattr(rec, group):
                if d not in self.downstreams:
                    raise ValueError(
                        f"recommended_downstream.{group} names {d!r}, which has no "
                        "downstreams entry (its data posture must be recorded, R13)"
                    )
        keys: set[tuple[str, str]] = set()
        for i in self.import_:
            if (i.repo, i.variant) in keys:
                raise ValueError(f"import lists {i.repo}#{i.variant} twice")
            keys.add((i.repo, i.variant))
        seen: set[tuple[str, str]] = set()
        for m in self.remote:
            if (m.repo, m.task) in seen:
                raise ValueError(f"remote lists {m.repo} for {m.task} twice")
            seen.add((m.repo, m.task))
        return self


def load_catalog(path: Path) -> HuggingFaceCatalog:
    return HuggingFaceCatalog.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def render(catalog: HuggingFaceCatalog) -> str:
    """The generated JSON, deterministic, in the camelCase the Models Service reads."""
    data = {
        "_generatedFrom": CATALOG_RELATIVE_PATH.as_posix(),
        "recommendedDownstream": catalog.recommended_downstream.model_dump(),
        "taskGroups": {k: list(v) for k, v in TASK_GROUPS.items()},
        "downstreams": {
            name: {
                "company": d.company,
                "trainsOnInput": d.trains_on_input,
                "retention": d.retention,
                "sources": list(d.sources),
                "reviewedAt": d.reviewed_at.isoformat(),
            }
            for name, d in sorted(catalog.downstreams.items())
        },
        "remote": [
            {
                "repo": m.repo,
                "task": m.task,
                "license": m.license,
                "trust": m.trust,
                "reviewedAt": m.reviewed_at.isoformat(),
            }
            for m in sorted(catalog.remote, key=lambda m: (m.task, m.repo))
        ],
    }
    return json.dumps(data, indent=2, sort_keys=False) + "\n"
