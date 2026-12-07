"""Test sets and ``tested`` evidence.

A catalog entry may be ``tested`` only when its ``trust_evidence`` records a complete run of the
task's fixed test set on a reference deployment, the measurements the spec names, and a named
reviewer's sign-off. This module defines:

* the test set, ``extensions/models/test-sets/<task>/<version>/test-set.yaml``: synthetic or
  licensed inputs only, with the coverage the spec sets per task;
* its thresholds, ``thresholds.yaml`` beside it: which metrics the evidence must record and the
  objective limits they must meet;
* :class:`TrustEvidence`, and :func:`evidence_problems`, which checks one evidence block
  against the entry it belongs to and the files on disk. Extlint gate G22 runs it for every
  ``tested`` entry, and G23 checks the test sets themselves.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

TEST_SETS_RELATIVE_PATH = Path("extensions/models/test-sets")
TEST_SET_FILE = "test-set.yaml"
THRESHOLDS_FILE = "thresholds.yaml"

Task = Literal[
    "text-to-image",
    "image-to-image",
    "text-to-video",
    "image-to-video",
    "automatic-speech-recognition",
    "text-to-speech",
]
#: The measurements every run records.
BASE_METRICS = ("p50_seconds", "p95_seconds", "cost_per_item_usd", "cold_start_seconds")
#: Tasks whose output only a person can judge.
SUBJECTIVE_TASKS = frozenset(
    {"text-to-image", "image-to-image", "text-to-video", "image-to-video", "text-to-speech"}
)
_REF = re.compile(r"^(?P<task>[a-z-]+)@(?P<version>[1-9][0-9]*)$")
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Provenance(_Strict):
    kind: Literal["synthetic", "licensed"]
    notes: str = Field(min_length=1)
    #: Required for ``licensed`` inputs: the SPDX id or licence name, and where it is recorded.
    license: str | None = None
    source: str | None = None

    @model_validator(mode="after")
    def _licensed(self) -> Provenance:
        if self.kind == "licensed" and not (self.license and self.source):
            raise ValueError("licensed inputs need their license and source")
        return self


class Item(_Strict):
    id: str
    category: str = Field(min_length=1)
    prompt: str | None = None
    aspect_ratio: str | None = None
    #: A file under the test set's ``inputs/``, pinned by SHA-256.
    input: str | None = None
    input_sha256: str | None = None
    #: ASR: the reference transcript the word error rate is measured against.
    reference: str | None = None

    @model_validator(mode="after")
    def _shape(self) -> Item:
        if not _ID.fullmatch(self.id):
            raise ValueError(f"item id {self.id!r} is not a lowercase id")
        if (self.input is None) != (self.input_sha256 is None):
            raise ValueError(f"{self.id}: input and input_sha256 go together")
        if self.input is not None:
            if not self.input.startswith("inputs/") or ".." in self.input.split("/"):
                raise ValueError(f"{self.id}: input must be a file under inputs/")
            if not _SHA256.fullmatch(self.input_sha256 or ""):
                raise ValueError(f"{self.id}: input_sha256 must be 64 lowercase hex characters")
        if self.aspect_ratio is not None and not re.fullmatch(
            r"[1-9][0-9]?:[1-9][0-9]?", self.aspect_ratio
        ):
            raise ValueError(f"{self.id}: aspect_ratio {self.aspect_ratio!r} is not W:H")
        return self


class TestSet(_Strict):
    api_version: Literal["medialake.test-set/v1"]
    task: Task
    version: int = Field(ge=1)
    description: str = Field(min_length=1)
    provenance: Provenance
    items: list[Item] = Field(min_length=1)

    @property
    def ref(self) -> str:
        return f"{self.task}@{self.version}"

    @model_validator(mode="after")
    def _coverage(self) -> TestSet:
        ids = [i.id for i in self.items]
        if len(set(ids)) != len(ids):
            raise ValueError("an item id is listed twice")
        problems = coverage_problems(self)
        if problems:
            raise ValueError("; ".join(problems))
        return self


def coverage_problems(ts: TestSet) -> list[str]:
    """Per-task minimums."""
    items = ts.items
    out: list[str] = []
    if ts.task == "text-to-image":
        if len(items) < 10:
            out.append("text-to-image needs at least 10 prompts")
        cats = {i.category for i in items}
        for need in ("people", "objects", "scenes", "text"):
            if need not in cats:
                out.append(f"text-to-image needs a '{need}' prompt")
        if len({i.aspect_ratio for i in items if i.aspect_ratio}) < 2:
            out.append("text-to-image needs at least two aspect ratios")
        if any(not i.prompt for i in items):
            out.append("every text-to-image item needs a prompt")
    elif ts.task == "image-to-image":
        if len(items) < 5:
            out.append("image-to-image needs at least 5 edits")
        if any(not (i.prompt and i.input) for i in items):
            out.append("every image-to-image item needs a prompt and an input image")
    elif ts.task in ("text-to-video", "image-to-video"):
        if sum(1 for i in items if i.prompt) < 3:
            out.append(f"{ts.task} needs at least 3 prompts")
        if ts.task == "image-to-video" and len({i.input for i in items if i.input}) < 2:
            out.append("image-to-video needs at least 2 source images")
    elif ts.task == "automatic-speech-recognition":
        if len(items) < 5:
            out.append("automatic-speech-recognition needs at least 5 clips")
        if any(not (i.input and i.reference) for i in items):
            out.append("every clip needs an input and a reference transcript")
    elif ts.task == "text-to-speech":
        if len(items) < 5 or any(not i.prompt for i in items):
            out.append("text-to-speech needs at least 5 lines")
    return out


class Limit(_Strict):
    max: float | None = None
    min: float | None = None

    @model_validator(mode="after")
    def _one(self) -> Limit:
        if (self.max is None) == (self.min is None):
            raise ValueError("a threshold has exactly one of max or min")
        return self


class Thresholds(_Strict):
    api_version: Literal["medialake.test-set-thresholds/v1"]
    test_set: str
    required_metrics: list[str]
    max_errors: int = Field(ge=0)
    metrics: dict[str, Limit] = Field(default_factory=dict)
    subjective_review: Literal["required", "not-required"]

    @model_validator(mode="after")
    def _consistent(self) -> Thresholds:
        missing = [m for m in BASE_METRICS if m not in self.required_metrics]
        if missing:
            raise ValueError(f"required_metrics must include {missing}")
        extra = [m for m in self.metrics if m not in self.required_metrics]
        if extra:
            raise ValueError(f"thresholds on metrics that are not required: {extra}")
        return self


class TrustEvidence(_Strict):
    """The record of a ``tested`` run, one per catalog entry."""

    deployment: str = Field(min_length=1)
    date: date
    revision: str | None = None
    profile: str | None = None
    #: Remote entries only: the downstream provider the run used.
    downstream: str | None = None
    instance_or_memory: str = Field(min_length=1)
    serving_image: str | None = None
    test_set: str
    executions: list[str] = Field(min_length=1)
    errors: int = Field(ge=0)
    metrics: dict[str, float]
    reviewer: str = Field(min_length=1)
    signed_off_at: date
    mr: str = Field(min_length=1)

    @model_validator(mode="after")
    def _shape(self) -> TrustEvidence:
        if not _REF.fullmatch(self.test_set):
            raise ValueError(f"test_set {self.test_set!r} is not <task>@<version>")
        if len(set(self.executions)) != len(self.executions):
            raise ValueError("an execution is listed twice")
        if self.revision is not None and not _COMMIT.fullmatch(self.revision):
            raise ValueError("revision must be a full commit SHA")
        for name in ("reviewer", "mr", "deployment"):
            if getattr(self, name).upper().startswith("TODO"):
                raise ValueError(
                    f"{name} is a placeholder: a maintainer signs off in the pull request"
                )
        if self.signed_off_at < self.date:
            raise ValueError("signed_off_at is before the run")
        return self


def load_test_set(root: Path, ref: str) -> tuple[TestSet, Thresholds, Path]:
    m = _REF.fullmatch(ref)
    if not m:
        raise ValueError(f"{ref!r} is not <task>@<version>")
    folder = root / m["task"] / m["version"]
    ts = TestSet.model_validate(
        yaml.safe_load((folder / TEST_SET_FILE).read_text(encoding="utf-8"))
    )
    th = Thresholds.model_validate(
        yaml.safe_load((folder / THRESHOLDS_FILE).read_text(encoding="utf-8"))
    )
    if ts.ref != ref or th.test_set != ref:
        raise ValueError(f"{folder}: test-set.yaml or thresholds.yaml names another test set")
    return ts, th, folder


def input_problems(ts: TestSet, folder: Path) -> list[str]:
    out = []
    for item in ts.items:
        if item.input is None:
            continue
        path = folder / item.input
        if not path.is_file():
            out.append(f"{item.id}: {item.input} is missing")
        elif hashlib.sha256(path.read_bytes()).hexdigest() != item.input_sha256:
            out.append(f"{item.id}: {item.input} does not match its input_sha256")
    return out


def evidence_problems(
    evidence: TrustEvidence,
    *,
    task: str,
    root: Path,
    revision: str | None = None,
    profile: str | None = None,
    remote: bool = False,
) -> list[str]:
    """Why ``evidence`` does not make its entry ``tested``; empty when it does."""
    out: list[str] = []
    try:
        ts, th, _ = load_test_set(root, evidence.test_set)
    except (OSError, ValueError) as exc:
        return [f"test set {evidence.test_set}: {exc}"]
    if ts.task != task:
        out.append(f"test set {ts.ref} is for {ts.task}, not {task}")
    if revision is not None and evidence.revision != revision:
        out.append(f"evidence is for revision {evidence.revision}, not the pinned {revision}")
    if profile is not None and evidence.profile != profile:
        out.append(f"evidence is for profile {evidence.profile}, not {profile}")
    if remote and not evidence.downstream:
        out.append("a remote run must name its downstream provider")
    if not remote and evidence.downstream:
        out.append("an import run has no downstream provider")
    if len(evidence.executions) < len(ts.items):
        out.append(f"{len(evidence.executions)} executions for {len(ts.items)} test items")
    if evidence.errors > th.max_errors:
        out.append(f"{evidence.errors} errors, the test set allows {th.max_errors}")
    for name in th.required_metrics:
        if name not in evidence.metrics:
            out.append(f"metric {name} is not recorded")
    for name, limit in th.metrics.items():
        value = evidence.metrics.get(name)
        if value is None:
            continue
        if limit.max is not None and value > limit.max:
            out.append(f"{name} {value} exceeds {limit.max}")
        if limit.min is not None and value < limit.min:
            out.append(f"{name} {value} is below {limit.min}")
    return out


__all__ = [
    "BASE_METRICS",
    "TEST_SETS_RELATIVE_PATH",
    "TestSet",
    "Thresholds",
    "TrustEvidence",
    "coverage_problems",
    "evidence_problems",
    "input_problems",
    "load_test_set",
]
