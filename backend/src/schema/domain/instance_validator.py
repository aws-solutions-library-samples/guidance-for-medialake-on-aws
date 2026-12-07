"""Validate an instance against the **compiled** artifact.

The retired model hand-rolled the validation: it walked ``compiled_schema["properties"]``
directly, checked required-ness, a basic type, an enum and numeric bounds, and
skipped anything it did not recognise. On a retired-model artifact — a flat property map —
that was merely limited. On a block-composed artifact it would be wrong in a way that
looks like success, because every field a block contributes arrives through a
``$ref`` into ``$defs``:

* ``$ref`` is not resolved, so a mounted block's properties are simply absent from
  ``properties`` and **nothing about them is checked at all**;
* ``unevaluatedProperties: false`` is not evaluated, so the mount-site closure that
  the compiler places has no effect;
* ``allOf`` from a root mount is not walked, so a root-mounted block is invisible.

A hand-rolled walk cannot be extended to cover these without becoming a JSON
Schema implementation. So this module delegates to ``jsonschema``'s
``Draft202012Validator`` — the **same** validator and the same pinned range the
consumer side already runs (``assets/domain/schema_validator.py``,
``entities/domain/schema_validator.py``). A producer validating on a different
implementation than its consumers is how a document passes here and fails there.

**The ``_block`` stamp is load-bearing, not decorative**. It is
what lets a validation error be grouped by the block a human has to go and edit,
what a capability lookup joins on, and what search groups by. It is written
**alongside** ``source_segment_ids``, never as a replacement: the G1 exact
subsumption path in ``moment_merge.py`` reads those ids and must keep working
untouched.

"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from domain.block_compiler import BLOCK_STAMP
from domain.records import block_major_token

__all__ = [
    "BLOCK_STAMP",
    "ValidationFailure",
    "group_failures_by_block",
    "stamp_block",
    "validate_instance",
]


@dataclass(frozen=True)
class ValidationFailure:
    """One validation failure, attributed to the block that declared the rule.

    ``block`` is read from the artifact's ``$defs`` key on the failure's schema
    path, which is the same ``{namespace}@{major}`` token the instance's stamp
    carries. That is what makes "which block rejected this" answerable without a
    second lookup.
    """

    path: str
    rule: str
    message: str
    block: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """The wire shape, matching the ``Problem.details`` array form."""
        payload: dict[str, Any] = {
            "field": self.path,
            "rule": self.rule,
            "message": self.message,
        }
        if self.block:
            payload["block"] = self.block
        return payload


def _block_sites(artifact: dict[str, Any]) -> tuple[dict[str, str], list[str]]:
    """Map each mount site's instance path to its block token, plus the root mounts.

    Built by walking the artifact rather than read off the schema path of a
    failure, because ``jsonschema`` **collapses ``$ref``**: a failure inside a
    referenced ``$defs`` entry reports ``['properties', 'technical', 'properties',
    'audio', 'required']`` with no ``$defs`` segment at all. Attribution therefore
    has to come from the artifact's own structure, which the compiler controls.

    Returns:
        ``(path -> token, [token, ...])`` — the second element is the root mounts in
        ``allOf`` order, so an ``allOf/<n>/...`` schema path resolves by index.
    """
    sites: dict[str, str] = {}
    roots: list[str] = []

    def token_of(node: Any) -> str | None:
        if not isinstance(node, dict):
            return None
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return ref[len("#/$defs/") :]
        items = node.get("items")
        if isinstance(items, dict):
            return token_of(items)
        return None

    def walk(node: Any, path: str) -> None:
        if not isinstance(node, dict):
            return
        token = token_of(node)
        if token is not None and path:
            sites[path] = token
            return
        for name, child in (node.get("properties") or {}).items():
            walk(child, f"{path}.{name}" if path else name)

    walk(artifact, "")
    for entry in artifact.get("allOf", []) or []:
        token = token_of(entry)
        if token is not None:
            roots.append(token)
    return sites, roots


def _attribute(
    instance_path: str, schema_path: list[Any], sites: dict[str, str], roots: list[str]
) -> str | None:
    """Which block declared the rule this failure violated.

    A root-mounted block's failures are identified by the ``allOf`` index in the
    schema path — that is the only place a root mount appears, since it contributes
    its properties to the instance's own object and so has no property path of its
    own. Everything else is longest-prefix matched against the mount sites, which
    is what attributes a failure on ``technical.audio.sampleRate`` to the block
    mounted at ``technical.audio``.

    ``None`` means the rule belongs to the **composition**, not to a block — a
    top-level ``required`` naming a mount, say. That is a different statement, and
    it is fixed in a different place, so it is not folded into an arbitrary block.
    """
    parts = [str(p) for p in schema_path]
    if parts and parts[0] == "allOf" and len(parts) > 1 and parts[1].isdigit():
        index = int(parts[1])
        if index < len(roots):
            return roots[index]
    if instance_path == "<root>":
        return None
    best: str | None = None
    for site in sites:
        is_prefix = instance_path == site or instance_path.startswith(f"{site}.")
        if is_prefix and (best is None or len(site) > len(best)):
            best = site
    return sites.get(best) if best else None


def _failure_path(error: Any) -> str:
    """The instance path a failure should be reported against.

    Normally ``absolute_path``. The exception is ``required``, whose violation
    ``jsonschema`` reports at the **containing object** rather than at the absent
    property — correctly, since the property is not there to have a path. But
    reporting ``<root>`` in the ``field`` key means an author reading a list of
    failures cannot tell *which* field is missing without parsing the message, and
    with several missing at once every entry looks identical.

    So a ``required`` failure is attributed to the missing property, appended to the
    containing path. The name comes from ``error.message``, which ``jsonschema``
    formats as ``'title' is a required property`` — parsed rather than taken from
    ``validator_value`` because that holds *every* required name, not the one that
    failed.
    """
    base = ".".join(str(p) for p in error.absolute_path)
    if str(error.validator) == "required":
        match = re.match(r"^'([^']+)' is a required property$", error.message)
        if match:
            missing = match.group(1)
            return f"{base}.{missing}" if base else missing
    return base or "<root>"


def validate_instance(
    instance: dict[str, Any], artifact: dict[str, Any]
) -> list[ValidationFailure]:
    """Validate ``instance`` against a compiled artifact, returning every failure.

    Every failure, not the first: an author fixing one field at a time against a
    fail-fast validator does one deploy per field.

    ``jsonschema`` is imported lazily so the pure-domain modules stay importable
    without it — the layer declares it, but a unit test that only touches the
    records should not need the dependency resolved.
    """
    from jsonschema import Draft202012Validator

    sites, roots = _block_sites(artifact)
    validator = Draft202012Validator(artifact)
    failures: list[ValidationFailure] = []
    for error in sorted(
        validator.iter_errors(instance), key=lambda e: (list(e.absolute_path), str(e.validator))
    ):
        path = _failure_path(error)
        failures.append(
            ValidationFailure(
                path=path,
                rule=str(error.validator),
                message=error.message,
                block=_attribute(path, list(error.absolute_schema_path), sites, roots),
            )
        )
    return failures


def group_failures_by_block(
    failures: list[ValidationFailure],
) -> dict[str, list[ValidationFailure]]:
    """Group failures by the block that declared the violated rule.

    This is the grouping the stamp exists for. Failures with no block — root-level
    ones — collect under ``"<composition>"`` rather than being dropped or merged
    into an arbitrary block, because "the composition requires this" is a
    different statement from "this block requires this" and they are fixed in
    different places.
    """
    grouped: dict[str, list[ValidationFailure]] = {}
    for failure in failures:
        grouped.setdefault(failure.block or "<composition>", []).append(failure)
    return grouped


def stamp_block(payload: dict[str, Any], *, namespace: str, major: int) -> dict[str, Any]:
    """Return ``payload`` with its ``_block`` stamp set.

    **Additive.** Nothing else in the payload is touched — in particular
    ``source_segment_ids`` is left exactly as it was, because the G1 exact
    subsumption path in ``assets``' ``moment_merge`` reads those ids and the stamp
    is not a replacement for them (the acceptance rule).

    The stamp is built from the block's **immutable** namespace, never its
    ``displayName``: a stamp that followed a mutable label would stop
    matching the ``$defs`` key and the ``const`` would start rejecting valid
    documents.
    """
    stamped = dict(payload)
    stamped[BLOCK_STAMP] = block_major_token(namespace, major)
    return stamped


def read_stamp(payload: dict[str, Any]) -> tuple[str, int] | None:
    """Read ``(namespace, major)`` back off a stamped payload.

    Returns ``None`` for an unstamped or malformed stamp rather than raising: a
    reader encountering an old row wants to know the stamp is absent, and a
    consumer that has to wrap every read in a try/except ends up swallowing more
    than it meant to.
    """
    raw = payload.get(BLOCK_STAMP)
    if not isinstance(raw, str) or "@" not in raw:
        return None
    namespace, _, major_text = raw.rpartition("@")
    if not namespace or not major_text.isdigit():
        return None
    return namespace, int(major_text)
