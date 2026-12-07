"""Code-owned runtime capability policy.

Maps each serving-profile class to the capabilities a driver must declare in the
trusted registry before a Deployment of that class may run on it. ``validate``
calls :func:`check`; a mismatch is ``DRIVER_CAPABILITY_REFUSED``. There is no runtime
override: the only way past a requirement is a reviewed security exception record,
``extensions/model-runtime-drivers/exceptions/<driver>-<profile>.md``, referenced by ID, with
a reviewer and an expiry.

It lives in the backend, not in ``infra/constants``, because validation runs in the
backend worker, which cannot import infra.

**Baseline status.** The values below are the baseline proposal for every
current profile class. They are reviewed with security, and that review is
part of ``sagemaker-async``'s acceptance record. A new driver family (for
example EKS) extends this policy with its own security review.

Pure Python: no AWS. The exception loader reads files; everything else is pure.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import ConfigDict, Field, ValidationError

from shared_utilities.models import SourceManifestModel

from .driver_registry import REGISTRY_RELATIVE_PATH, DriverEntry
from .errors import CapabilityRefusedError, ErrorCode, RegistryError

__all__ = [
    "EXCEPTIONS_RELATIVE_PATH",
    "EXCEPTION_MAX_DAYS",
    "EXCEPTION_WARN_DAYS",
    "ISOLATED_NETWORK_MODES",
    "PROFILE_CLASSES",
    "POLICY",
    "ExceptionRecord",
    "PolicyDecision",
    "ProfileClass",
    "Requirement",
    "check",
    "audit_exceptions",
    "default_exceptions_dir",
    "load_exception_record",
]

#: ``package``: a built-in package's first-party-reviewed weights (the implicit profile of
#: every ``extensions/models`` package). ``hub-import``: Hub-imported or other
#: third-party weights. ``llm``: large-language-model serving profiles.
ProfileClass = Literal["package", "hub-import", "llm"]
PROFILE_CLASSES: tuple[ProfileClass, ...] = ("package", "hub-import", "llm")

#: Network modes with no general egress: S3 through a gateway endpoint inside an isolated
#: VPC, or a private cluster network.
ISOLATED_NETWORK_MODES = frozenset({"vpc-isolated-s3-only", "cluster-private"})
#: Image delivery that pins the image by digest from the account's private ECR.
DIGEST_IMAGE_DELIVERY = frozenset({"ecr-private-digest"})
#: Bundle delivery from account S3 that the serving container reads and can verify
#: against ``bundleDigest`` at startup.
VERIFIABLE_BUNDLE_DELIVERY = frozenset({"s3-uncompressed-model-data-source", "s3-read-at-start"})


@dataclass(frozen=True)
class Requirement:
    id: str
    description: str
    holds: Callable[[DriverEntry, str | None], bool]


def _isolated_network(entry: DriverEntry, _accelerator: str | None) -> bool:
    return bool(set(entry.capabilities.network.modes) & ISOLATED_NETWORK_MODES)


def _no_general_egress(entry: DriverEntry, _accelerator: str | None) -> bool:
    # Every mode the driver can run in must be isolated; a driver that can also run with
    # general egress could be placed in that mode by a location.
    return set(entry.capabilities.network.modes) <= ISOLATED_NETWORK_MODES


def _digest_image(entry: DriverEntry, _accelerator: str | None) -> bool:
    a = entry.capabilities.artifacts
    return a is not None and a.image in DIGEST_IMAGE_DELIVERY


def _verifiable_bundle(entry: DriverEntry, _accelerator: str | None) -> bool:
    a = entry.capabilities.artifacts
    return a is not None and a.bundle in VERIFIABLE_BUNDLE_DELIVERY


def _accelerator(entry: DriverEntry, accelerator: str | None) -> bool:
    return accelerator is None or accelerator in entry.capabilities.accelerators


def _async_invocation(entry: DriverEntry, _accelerator: str | None) -> bool:
    return entry.capabilities.invocation.async_


_BASELINE: tuple[Requirement, ...] = (
    Requirement(
        "network-isolated",
        "network.modes ∩ {vpc-isolated-s3-only, cluster-private} ≠ ∅",
        _isolated_network,
    ),
    Requirement("no-general-egress", "every network mode is isolated", _no_general_egress),
    Requirement("image-by-digest", "artifacts.image is ecr-private-digest", _digest_image),
    Requirement(
        "bundle-digest-verified",
        "artifacts.bundle is staged from account S3 and verified at startup",
        _verifiable_bundle,
    ),
    Requirement("accelerator", "declares the accelerator the profile needs", _accelerator),
)

#: profile class → requirements. Code-owned; change only with a security review.
POLICY: dict[ProfileClass, tuple[Requirement, ...]] = {
    "package": _BASELINE,
    "hub-import": _BASELINE,
    "llm": (
        *_BASELINE,
        Requirement(
            "async-invocation", "invocation.async is offered to callers", _async_invocation
        ),
    ),
}


# ---------------------------------------------------------------------------
# Security exceptions
# ---------------------------------------------------------------------------

_FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


class ExceptionRecord(SourceManifestModel):
    """Front matter of ``extensions/model-runtime-drivers/exceptions/<driver>-<profile>.md``."""

    model_config = ConfigDict(strict=False, frozen=True)

    id: str = Field(pattern=r"^MRX-\d{4}$")
    driver: str
    profile_class: ProfileClass
    waives: list[str] = Field(min_length=1)
    reviewer: str = Field(min_length=1)
    approved_on: date
    expires_on: date
    reason: str = Field(min_length=1)


EXCEPTIONS_RELATIVE_PATH = Path("extensions/model-runtime-drivers/exceptions")


def default_exceptions_dir() -> Path | None:
    """The repository's exception directory, found beside the driver registry."""
    for parent in Path(__file__).resolve().parents:
        if (parent / REGISTRY_RELATIVE_PATH).is_file():
            return parent / EXCEPTIONS_RELATIVE_PATH
    return None


def load_exception_record(path: Path) -> ExceptionRecord:
    text = path.read_text(encoding="utf-8")
    m = _FRONTMATTER.match(text)
    if not m:
        raise RegistryError(ErrorCode.REGISTRY_INVALID, f"{path.name}: no YAML front matter")
    try:
        record = ExceptionRecord.model_validate(yaml.safe_load(m.group(1)))
    except (ValidationError, yaml.YAMLError) as exc:
        raise RegistryError(ErrorCode.REGISTRY_INVALID, f"{path.name}: {exc}") from exc
    expected = f"{record.driver}-{record.profile_class}.md"
    if path.name != expected:
        raise RegistryError(
            ErrorCode.REGISTRY_INVALID, f"{path.name}: an exception for this pair is {expected}"
        )
    if record.expires_on <= record.approved_on:
        raise RegistryError(ErrorCode.REGISTRY_INVALID, f"{path.name}: expires before approval")
    return record


def _referenced_exceptions(
    entry: DriverEntry, profile_class: ProfileClass, ids: Iterable[str], directory: Path | None
) -> dict[str, ExceptionRecord]:
    ids = list(ids)
    if not ids:
        return {}
    path = (directory / f"{entry.id}-{profile_class}.md") if directory else None
    if path is None or not path.is_file():
        raise CapabilityRefusedError(
            f"exception(s) {ids} referenced but no record exists for {entry.id}-{profile_class}",
            (),
        )
    record = load_exception_record(path)
    if record.id not in ids:
        raise CapabilityRefusedError(
            f"exception record {record.id} for {entry.id}-{profile_class} is not referenced", ()
        )
    return {record.id: record}


#: The longest an exception may run before it is reviewed again.
EXCEPTION_MAX_DAYS = 365
#: CI fails this many days before an exception expires, so it is renewed or removed while
#: the driver still installs, not after it starts being refused.
EXCEPTION_WARN_DAYS = 30


def audit_exceptions(
    directory: Path, registry_driver_ids: Iterable[str], *, today: date
) -> list[str]:
    """Every problem with the exception records in ``directory`` (the CI check).

    A record must parse, name a registered driver, waive only requirements its profile class
    has, run at most :data:`EXCEPTION_MAX_DAYS`, and not expire within
    :data:`EXCEPTION_WARN_DAYS` of ``today``. Record IDs must be unique.
    """
    problems: list[str] = []
    drivers = set(registry_driver_ids)
    seen: dict[str, str] = {}
    if not directory.is_dir():
        return problems
    for path in sorted(directory.glob("*.md")):
        if path.name == "README.md":
            continue
        try:
            record = load_exception_record(path)
        except RegistryError as exc:
            problems.append(str(exc))
            continue
        where = f"{path.name} ({record.id})"
        if record.id in seen:
            problems.append(f"{where}: ID already used by {seen[record.id]}")
        seen[record.id] = path.name
        if record.driver not in drivers:
            problems.append(f"{where}: driver {record.driver!r} is not in the registry")
        known = {r.id for r in POLICY[record.profile_class]}
        unknown = sorted(set(record.waives) - known)
        if unknown:
            problems.append(
                f"{where}: waives {unknown}, not requirements of {record.profile_class!r}"
            )
        if (record.expires_on - record.approved_on).days > EXCEPTION_MAX_DAYS:
            problems.append(f"{where}: runs longer than {EXCEPTION_MAX_DAYS} days")
        left = (record.expires_on - today).days
        if left <= 0:
            problems.append(f"{where}: expired on {record.expires_on}")
        elif left <= EXCEPTION_WARN_DAYS:
            problems.append(f"{where}: expires on {record.expires_on}, renew or remove it")
    return problems


# ---------------------------------------------------------------------------
# Check
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolicyDecision:
    driver: str
    profile_class: ProfileClass
    #: requirement id → exception id that waived it
    waived: dict[str, str]


def check(
    entry: DriverEntry,
    profile_class: ProfileClass,
    *,
    accelerator: str | None = None,
    exception_ids: Iterable[str] = (),
    exceptions_dir: Path | None = None,
    today: date | None = None,
) -> PolicyDecision:
    """Refuse ``entry`` for ``profile_class`` unless every requirement holds or is waived.

    ``exception_ids`` are the IDs the profile or deployment references; a referenced
    record must exist, match this driver and profile class, be unexpired on ``today``
    and name each requirement it waives.
    """
    if profile_class not in POLICY:
        raise CapabilityRefusedError(f"unknown profile class {profile_class!r}", ())
    today = today or date.today()
    directory = exceptions_dir if exceptions_dir is not None else default_exceptions_dir()
    records = _referenced_exceptions(entry, profile_class, exception_ids, directory)

    failed: list[str] = []
    waived: dict[str, str] = {}
    for req in POLICY[profile_class]:
        if req.holds(entry, accelerator):
            continue
        record = next(
            (
                r
                for r in records.values()
                if req.id in r.waives and r.driver == entry.id and r.profile_class == profile_class
            ),
            None,
        )
        if record is not None and today < record.expires_on:
            waived[req.id] = record.id
        else:
            failed.append(req.id)
    if failed:
        raise CapabilityRefusedError(
            f"{entry.label} is refused for profile class {profile_class!r}: " + ", ".join(failed),
            tuple(failed),
        )
    return PolicyDecision(driver=entry.id, profile_class=profile_class, waived=waived)
