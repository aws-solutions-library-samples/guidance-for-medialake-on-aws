"""The Model part of the runtime descriptor.

The Models Service reads two things from the table to call a model: the Model's
``descriptor`` (identity, capability and the catalog fields the catalog sync and pricing
read) and each Deployment's ``target_descriptor`` (built by the Deployment's driver).
This module builds the first. It is written at install, and rewritten by an upgrade that
changes the desired version, so the catalog never has to read a package manifest itself.

Storage convention (AGENTS rule 12): snake_case keys; the API renders camelCase. The
TypeScript parser in ``backend/src/models/infra/runtime-descriptors.ts`` reads exactly this
shape, and ``backend/tests/models/runtime/test_runtime_descriptor_fixture.py`` pins the two
sides together with a committed fixture.

Built-in packages are first-party reviewed weights, so their trust mark is ``tested``.
Hub imports pass their catalog entry's trust level and evidence (``unreviewed`` and
none for an admin import) and a ``source`` block naming the repository and the commit now
served. :func:`refresh_catalog` keeps those, and ``locations``, current when an
upgrade completes; the ``provider_model_id`` never changes, so tenant policies, aliases and
pipeline references stay valid.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from ..manifest import Capability, ModelPackage
from .entities import Model

__all__ = ["MODALITIES", "Trust", "build_model_descriptor", "hub_source", "refresh_catalog"]

Trust = Literal["tested", "reviewed", "unreviewed"]

#: What each capability takes in and produces (the catalog's ``modalities`` field).
MODALITIES: dict[Capability, dict[str, list[str]]] = {
    "transcribe": {"in": ["audio"], "out": ["text"]},
    "audio": {"in": ["audio"], "out": ["audio"]},
    "embed": {"in": ["image", "text"], "out": ["embedding"]},
    "decide": {"in": ["image", "text"], "out": ["text"]},
    "vision": {"in": ["image"], "out": ["labels"]},
    "image": {"in": ["text"], "out": ["image"]},
    "video": {"in": ["text", "image"], "out": ["video"]},
    "text": {"in": ["text"], "out": ["text"]},
    "segment": {"in": ["image", "text"], "out": ["masks"]},
    "upscale": {"in": ["video", "image"], "out": ["video", "image"]},
}


def build_model_descriptor(
    model: Model,
    package: ModelPackage,
    *,
    locations: list[str],
    trust: Trust = "tested",
    trust_evidence: Mapping[str, Any] | None = None,
    source: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The descriptor's Model part for ``model`` installed from ``package``.

    ``locations`` are the location IDs the Model has Deployments in (currently ``home``).
    The result is plain JSON-compatible data in the storage convention.
    """
    meta, spec = package.metadata, package.spec
    speech = spec.speech.model_dump(mode="json") if spec.speech is not None else None
    limits = spec.limits.model_dump(mode="json") if spec.limits is not None else {}
    return {
        "installation_id": model.installation_id,
        "source_key": model.source_key,
        "provider_model_id": model.provider_model_id,
        "model_id": meta.model_id,
        "desired_version": model.desired_version,
        "capability": meta.capability,
        "catalog": {
            "display_name": meta.name,
            "license": meta.license,
            "modalities": dict(MODALITIES[meta.capability]),
            "speech": speech,
            "limits": limits,
            "billing": spec.billing.model_dump(mode="json"),
            # The ONNX graph contract: catalog sync publishes the dimension, and
            # the lambda-container driver hands it to the serving image.
            "embedding": spec.embedding.model_dump(mode="json") if spec.embedding else None,
            # The vision graph contract: catalog sync publishes the task.
            "vision": spec.vision.model_dump(mode="json") if spec.vision else None,
            # The chat contract (vllm-async): catalog sync publishes the context length.
            "text": spec.text.model_dump(mode="json") if spec.text else None,
            # The segmentation contract (sam-async): catalog sync publishes the task.
            "segmentation": (
                spec.segmentation.model_dump(mode="json") if spec.segmentation else None
            ),
            # The upscaling contract (seedvr-async): catalog sync publishes the tasks.
            "upscale": spec.upscale.model_dump(mode="json") if spec.upscale else None,
            "trust": trust,
            "trust_evidence": dict(trust_evidence) if trust_evidence else None,
            "source": dict(source) if source else None,
            "locations": sorted(set(locations)),
        },
        "placement": {
            "strategy": model.placement.strategy.value,
            "min_ready": model.placement.min_ready,
        },
        "reuses_outputs_from": list(spec.reuses_outputs_from),
        # A closed singleton binding: the driver names the resource after it.
        "platform_binding": spec.platform_binding,
    }


def hub_source(
    *, repo: str, revision: str, variant: str, profile: str, admin_import: bool, gated: bool
) -> dict[str, Any]:
    """``catalog.source`` for a Hub installation; ``revision`` is the full commit served."""
    return {
        "type": "huggingface",
        "repo": repo,
        "revision": revision,
        "variant": variant,
        "profile": profile,
        "admin_import": admin_import,
        "gated": gated,
    }


def refresh_catalog(
    descriptor: Mapping[str, Any],
    *,
    version: str,
    trust: str | None,
    trust_evidence: Mapping[str, Any] | None,
    locations: list[str],
) -> dict[str, Any]:
    """The descriptor's ``catalog`` once ``version`` serves on every live Deployment.

    The served commit, its trust and evidence and the serving locations change; identity
    (``provider_model_id``) does not.
    """
    catalog = dict(descriptor.get("catalog") or {})
    if trust is not None:
        catalog["trust"] = trust
    catalog["trust_evidence"] = dict(trust_evidence) if trust_evidence else None
    source = catalog.get("source")
    if isinstance(source, Mapping) and source.get("type") == "huggingface":
        catalog["source"] = {**source, "revision": version}
    catalog["locations"] = sorted(set(locations))
    return catalog
