"""The models the platform itself needs, installed and kept current without a person.

A package with a closed ``platform_binding`` is a singleton Search calls at a
name CDK already knows: the search intent router. Nobody picks it from a list, so nobody
installs it. This module makes sure it is installed at home, and moves it to the newest
shipped release when one appears.

It runs from the ``modelctl-api`` Lambda on a schedule (``{"action": "ensure_platform_models"}``)
and uses the same preview, install and upgrade calls as a person does, so every check and
every audit event applies. It is idempotent: with the model installed and current it reads
the table and writes nothing.

A model in any state other than ``ready`` is left alone. ``installing`` and ``updating`` are
the work this started; ``removing`` finishes before the next run installs it again; a
``failed`` one stays visible to the operator rather than being retried in a loop.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

from ..packages import list_shipped_packages
from ..state.enums import ModelStatus, PreviewStatus
from ..state.identity import parse_source_key
from ..state.platform_binding import PLATFORM_BINDINGS
from . import service
from .requests import InstallBody, PreviewCreateBody, UpgradeBody

__all__ = ["PLATFORM_ACTOR", "ensure_platform_models", "platform_source_keys"]

logger = Logger(child=True)

PLATFORM_ACTOR = "platform.bootstrap"


def platform_source_keys() -> frozenset[str]:
    """The sourceKeys the platform manages: no one installs or removes these by hand."""
    return frozenset(rule.source_key for rule in PLATFORM_BINDINGS.values())


def _newest(rt: service.Runtime, model_id: str) -> Any | None:
    shipped = list_shipped_packages(rt.packages)  # type: ignore[arg-type]
    return next((p for p in shipped if p.package.metadata.model_id == model_id), None)


def _install(rt: service.Runtime, binding: str, package: Any) -> str:
    meta = package.package.metadata
    ref = package.package.spec.runtime.drivers[0]
    source = {"type": "package", "modelId": meta.model_id, "version": meta.version}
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
        actor=PLATFORM_ACTOR,
    )
    if preview.status != PreviewStatus.APPLICABLE:
        return f"refused:{preview.refusal_code or preview.status.value}"
    # One key per binding and release: a retried run replays the same install.
    key = f"platform-bootstrap:{binding}:{meta.version}"
    result = service.install(
        rt,
        InstallBody.model_validate({"previewId": preview.preview_id, "source": source}),
        key,
        actor=PLATFORM_ACTOR,
    )
    return f"installing:{result.installation_id}"


def _upgrade(rt: service.Runtime, binding: str, installation_id: str, package: Any) -> str:
    version = package.package.metadata.version
    preview = service.create_preview(
        rt,
        PreviewCreateBody.model_validate(
            {"operation": "upgrade", "installationId": installation_id, "targetVersion": version}
        ),
        actor=PLATFORM_ACTOR,
    )
    if preview.status != PreviewStatus.APPLICABLE:
        return f"refused:{preview.refusal_code or preview.status.value}"
    key = f"platform-bootstrap:{binding}:{installation_id}:{version}"
    service.upgrade(
        rt,
        installation_id,
        UpgradeBody.model_validate({"previewId": preview.preview_id, "targetVersion": version}),
        key,
        actor=PLATFORM_ACTOR,
    )
    return f"upgrading:{version}"


def ensure_platform_models(rt: service.Runtime) -> dict[str, str]:
    """Install or upgrade each platform-bound model; the outcome per binding, for the log."""
    installed = {
        p.model.source_key: p for p in service.list_installations(rt) if p.model is not None
    }
    outcome: dict[str, str] = {}
    for binding, rule in PLATFORM_BINDINGS.items():
        _, model_id, _variant = parse_source_key(rule.source_key)
        try:
            package = _newest(rt, model_id)
            if package is None:
                outcome[binding] = "no-package-shipped"
                continue
            part = installed.get(rule.source_key)
            if part is None or part.model is None:
                outcome[binding] = _install(rt, binding, package)
            elif part.model.aggregate_status != ModelStatus.READY:
                outcome[binding] = f"waiting:{part.model.aggregate_status.value}"
            elif part.model.desired_version != package.package.metadata.version:
                outcome[binding] = _upgrade(rt, binding, part.model.installation_id, package)
            else:
                outcome[binding] = "current"
        except Exception as exc:  # noqa: BLE001 - one binding never blocks the next run
            logger.exception("platform model could not be ensured", extra={"binding": binding})
            outcome[binding] = f"error:{type(exc).__name__}"
    return outcome
