"""Model requirements: install the self-hosted model a template package needs.

A template package declares ``model_requirements`` (``modelId`` plus a version range) for
the models its pipelines call. Up to now the import plan only reported whether each was
installed, and an operator installed it by hand; on a fresh deployment every voice and
diarization step failed ``MODEL_REMOVED`` until somebody did. The Templates Service now
calls :func:`ensure_requirement` for each declared requirement when a package is installed
or upgraded, and records the outcome in the installation.

It uses the same preview, install and upgrade calls as a person does (as
:mod:`.platform_models` does for the platform's own models), so every check and audit
event applies. It is idempotent: a requirement already met reads the table and writes
nothing, and an installation already on its way is left to finish.

The placement is the package's default: one member at ``home``, the package's Lambda
driver when it declares one (no idle cost), else its first driver.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from ..errors import SourceConflictError, StateError
from ..semver import parse_range, parse_version
from ..state.enums import ModelStatus, PreviewStatus
from ..state.identity import package_source_key
from . import service
from .requests import InstallBody, PreviewCreateBody, UpgradeBody

__all__ = ["RequirementOutcome", "ensure_requirement"]

#: The driver a requirement prefers: billed per invocation, nothing runs when idle.
_PREFERRED_DRIVER = "lambda-container"
_VERSION = re.compile(r"^\d+\.\d+\.\d+$")

#: Outcomes. ``met``: an installation in range is ready. ``pending``: one is installing or
#: upgrading. ``install`` / ``upgrade``: this call started one (or would, on a dry run).
#: ``waiting``: an installation exists in a state an operator must settle (failed,
#: degraded). ``unavailable``: no shipped release satisfies the range. ``refused``: the
#: placement preview refused the install.
MET, PENDING, INSTALL, UPGRADE, WAITING, UNAVAILABLE, REFUSED = (
    "met",
    "pending",
    "install",
    "upgrade",
    "waiting",
    "unavailable",
    "refused",
)


@dataclass(frozen=True)
class RequirementOutcome:
    model_id: str
    version_range: str
    action: str
    version: str | None = None
    installation_id: str | None = None
    status: str | None = None
    detail: str | None = None
    dry_run: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _range(text: str) -> Any:
    """A comparator range; ``^X.Y.Z`` (the templates manifests' caret) is accepted too."""
    text = text.strip()
    if text.startswith("^"):
        major, minor, patch = parse_version(text[1:])
        upper = f"{major + 1}.0.0" if major else f"0.{minor + 1}.0"
        text = f">={major}.{minor}.{patch} <{upper}"
    return parse_range(text)


def _shipped_versions(rt: service.Runtime, model_id: str) -> list[str]:
    """Every shipped release of ``model_id``, newest first."""
    root = getattr(rt.packages, "root", None)
    directory = root / model_id if root is not None else None
    if directory is None or not directory.is_dir():
        return []
    versions = [v.name for v in directory.iterdir() if v.is_dir() and _VERSION.match(v.name)]
    return sorted(versions, key=parse_version, reverse=True)


def _newest_in_range(rt: service.Runtime, model_id: str, wanted: Any) -> Any | None:
    for version in _shipped_versions(rt, model_id):
        if not wanted.contains(version):
            continue
        try:
            package = rt.packages.load(model_id, version)
        except Exception:  # noqa: BLE001 - a release that does not load is not offered
            continue
        if package.package.metadata.source.type == "first-party":
            continue
        return package
    return None


def _driver(package: Any) -> Any:
    drivers = list(package.package.spec.runtime.drivers)
    return next((d for d in drivers if d.driver == _PREFERRED_DRIVER), drivers[0])


def ensure_requirement(
    rt: service.Runtime,
    model_id: str,
    version_range: str,
    *,
    actor: str,
    dry_run: bool = False,
) -> RequirementOutcome:
    """Make sure an installation of ``model_id`` in ``version_range`` exists or is coming.

    Raises ``ValueError`` on a malformed range. Every other condition is an outcome.
    """
    wanted = _range(version_range)
    source_key = package_source_key(model_id)
    current = next(
        (
            p
            for p in service.list_installations(rt)
            if p.model is not None and p.model.source_key == source_key
        ),
        None,
    )

    def outcome(action: str, **kw: Any) -> RequirementOutcome:
        return RequirementOutcome(model_id, version_range, action, dry_run=dry_run, **kw)

    if current is not None:
        model = current.model
        status = model.aggregate_status
        common = {
            "version": model.desired_version,
            "installation_id": model.installation_id,
            "status": status.value,
        }
        in_range = bool(model.desired_version) and wanted.contains(model.desired_version)
        if status in (ModelStatus.INSTALLING, ModelStatus.UPGRADING, ModelStatus.REMOVING):
            return outcome(PENDING, **common)
        if status != ModelStatus.READY:
            return outcome(WAITING, **common)
        if in_range:
            return outcome(MET, **common)
        package = _newest_in_range(rt, model_id, wanted)
        if package is None:
            return outcome(UNAVAILABLE, **common, detail="no shipped release is in range")
        target = package.package.metadata.version
        if dry_run:
            return outcome(UPGRADE, **{**common, "version": target})
        preview = service.create_preview(
            rt,
            PreviewCreateBody.model_validate(
                {
                    "operation": "upgrade",
                    "installationId": model.installation_id,
                    "targetVersion": target,
                }
            ),
            actor=actor,
        )
        if preview.status != PreviewStatus.APPLICABLE:
            return outcome(REFUSED, **common, detail=preview.refusal_code or preview.status.value)
        try:
            service.upgrade(
                rt,
                model.installation_id,
                UpgradeBody.model_validate(
                    {"previewId": preview.preview_id, "targetVersion": target}
                ),
                f"model-requirement:{model.installation_id}:{target}:{preview.preview_id}",
                actor=actor,
            )
        except StateError as exc:
            # Another caller moved the installation first (a concurrent upgrade).
            return outcome(PENDING, **common, detail=str(exc))
        return outcome(UPGRADE, **{**common, "version": target, "status": "upgrading"})

    package = _newest_in_range(rt, model_id, wanted)
    if package is None:
        return outcome(UNAVAILABLE, detail="no shipped release is in range")
    version = package.package.metadata.version
    if dry_run:
        return outcome(INSTALL, version=version)
    ref = _driver(package)
    source = {"type": "package", "modelId": model_id, "version": version}
    preview = service.create_preview(
        rt,
        PreviewCreateBody.model_validate(
            {
                "operation": "install",
                "source": source,
                "placement": {
                    "strategy": "single",
                    "members": [
                        {
                            "locationId": "home",
                            "profile": "package",
                            "driver": ref.driver,
                            "imageKey": f"{ref.image_contract}#{ref.architectures[0]}",
                        }
                    ],
                },
            }
        ),
        actor=actor,
    )
    if preview.status != PreviewStatus.APPLICABLE:
        return outcome(
            REFUSED, version=version, detail=preview.refusal_code or preview.status.value
        )
    # The key names the preview: a model removed and needed again is a new install, which
    # a key per release would refuse as reused. Two imports racing for one model are
    # settled by the table's one-installation-per-source rule: the second is pending.
    try:
        result = service.install(
            rt,
            InstallBody.model_validate({"previewId": preview.preview_id, "source": source}),
            f"model-requirement:{model_id}:{version}:{preview.preview_id}",
            actor=actor,
        )
    except SourceConflictError as exc:
        return outcome(PENDING, version=version, installation_id=exc.existing_installation_id)
    return outcome(
        INSTALL, version=version, installation_id=result.installation_id, status="installing"
    )
