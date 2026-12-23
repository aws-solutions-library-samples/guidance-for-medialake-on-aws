"""The metadata namespace rule: a write needs a block that can validate it.

A namespace is a schema block. A metadata write to a namespace is refused unless the Schema
service names a block for it and that block has a major a writer may validate against:

* no block claims the namespace (a clean ``404``)      -> 422 ``METADATA_NAMESPACE_NOT_GOVERNED``
* a block exists, no major resolves (draft only, or
  the block is archived)                               -> 422 ``METADATA_NAMESPACE_NO_USABLE_MAJOR``
* an asset-level write names a block of scope ``representation`` (a per-file namespace)
                                                       -> 422 ``METADATA_NAMESPACE_WRONG_SCOPE``
* the Schema service cannot answer                     -> 503 ``SCHEMA_UNAVAILABLE``
  (:class:`~shared_utilities.schema_client.SchemaUnavailableError`)

Nothing is stored on any of the three. Both write paths (assets, entities), the segment plane
and the pipeline node client share these types so the wire codes cannot drift.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.exceptions import MediaLakeError

NOT_GOVERNED_CODE = "METADATA_NAMESPACE_NOT_GOVERNED"
NO_USABLE_MAJOR_CODE = "METADATA_NAMESPACE_NO_USABLE_MAJOR"
WRONG_SCOPE_CODE = "METADATA_NAMESPACE_WRONG_SCOPE"

#: Block scope of a per-file namespace: its values are read out of a file, never written whole.
REPRESENTATION_SCOPE = "representation"

#: Block lineage status once every major is archived (terminal).
_ARCHIVED = "archived"


class NamespaceNotGoverned(MediaLakeError):  # noqa: N818 - a named refusal, not a fault
    """No block claims the namespace (422). Nothing is stored."""

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        message = (
            f"No schema block claims the namespace '{namespace}'; publish a block for it "
            "before writing metadata there."
        )
        super().__init__(
            message,
            error_code=NOT_GOVERNED_CODE,
            status_code=422,
            field=namespace,
            details=[{"field": namespace, "message": message}],
        )


class NamespaceNoUsableMajor(MediaLakeError):  # noqa: N818 - a named refusal, not a fault
    """The namespace's block has no major a writer may validate against (422)."""

    def __init__(self, namespace: str) -> None:
        self.namespace = namespace
        message = (
            f"The schema block for the namespace '{namespace}' has no active or deprecated "
            "major; publish a major before writing metadata there."
        )
        super().__init__(
            message,
            error_code=NO_USABLE_MAJOR_CODE,
            status_code=422,
            field=namespace,
            details=[{"field": namespace, "message": message}],
        )


class NamespaceWrongScope(MediaLakeError):  # noqa: N818 - a named refusal, not a fault
    """The namespace's block has a scope this write path does not serve (422)."""

    def __init__(self, namespace: str, scope: str, expected: str) -> None:
        self.namespace = namespace
        self.scope = scope
        message = (
            f"The namespace '{namespace}' is a '{scope}' namespace and cannot be written "
            f"here; this write path accepts '{expected}' namespaces only."
        )
        super().__init__(
            message,
            error_code=WRONG_SCOPE_CODE,
            status_code=422,
            field=namespace,
            details=[{"field": namespace, "message": message}],
        )


def usable_major(config: dict[str, Any]) -> int | None:
    """The newest major a writer may validate against, from a by-namespace config body.

    ``resolvableMajor`` (active or deprecated), falling back to ``activeMajor`` for a service
    that predates it. ``None`` when the block is archived or has none.

    Raises:
        TypeError: the major is present but not an integer (an unreadable body).
    """
    if str(config.get("status") or "").lower() == _ARCHIVED:
        return None
    major = config.get("resolvableMajor", config.get("activeMajor"))
    if major is None:
        return None
    if isinstance(major, bool) or not isinstance(major, int):
        raise TypeError(f"resolvableMajor must be an integer, got {type(major).__name__}")
    return major


def require_usable_block(namespace: str, config: dict[str, Any]) -> int:
    """The usable major of ``namespace``, or :class:`NamespaceNoUsableMajor`."""
    major = usable_major(config)
    if major is None or not config.get("blockId"):
        raise NamespaceNoUsableMajor(namespace)
    return major


def require_scope(
    namespace: str,
    config: dict[str, Any],
    *,
    expected: str | None = None,
    refused: str | None = None,
) -> None:
    """Refuse a namespace whose block scope does not fit the write path.

    Give ``expected`` to accept that scope only (entity writes), or ``refused`` to refuse that
    scope only (asset writes refuse ``representation``). A config with no ``scope`` (a service
    that predates it) passes, so the check never invents a refusal.

    Raises:
        NamespaceWrongScope: the block's scope is refused or is not the expected one.
    """
    scope = str(config.get("scope") or "").lower()
    if not scope:
        return
    if refused is not None and scope == refused:
        raise NamespaceWrongScope(namespace, scope, "asset")
    if expected is not None and scope != expected:
        raise NamespaceWrongScope(namespace, scope, expected)


__all__ = [
    "NOT_GOVERNED_CODE",
    "NO_USABLE_MAJOR_CODE",
    "REPRESENTATION_SCOPE",
    "WRONG_SCOPE_CODE",
    "NamespaceNoUsableMajor",
    "NamespaceNotGoverned",
    "NamespaceWrongScope",
    "require_scope",
    "require_usable_block",
    "usable_major",
]
