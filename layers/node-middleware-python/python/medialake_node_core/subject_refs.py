"""Resolution of ``{{subject.*}}`` config references.

The subject is the asset the run was launched on. A node DECLARES what it needs
from that asset once, in its manifest's ``consumes`` block::

    "consumes": {"subject": "required", "accepts": ["proxy/viewing", "source/original"]}

so a config template only has to *reference* the result::

    {{subject.url}}                                 the primary component's URL
    {{subject.uri}}                                 its s3:// URI
    {{subject.assetId}}                             the asset id
    {{subject.purpose}}                             which accepts entry matched
    {{subject.representationId}}
    {{subject.structure}}
    {{subject.componentCount}}
    {{subject.component(role=audio.dialogue).url}}  one component by role
    {{subject.component(role=audio.dialogue).uri}}
    {{subject.segment.startMs}}                     an asset-segment subject's window
    {{subject.segment.endMs}}
    {{subject.segment.durationMs}}
    {{subject.segment.extent}}                      the extent as declared
    {{subject.pinnedVersions}}                      {namespace: version} at run start

Deliberately, a template cannot restate ``accepts``. Two places to declare the same
requirement is two places to disagree, and the manifest is the one a deploy-time check
and an authoring UI can both read.

Every unresolvable reference RAISES. A template that silently became ``None`` is how a
node ends up handing an empty string to ffmpeg and reporting success.
"""

from __future__ import annotations

import re
from typing import Any

from medialake_node_core.assets import ResolvedSubject

__all__ = ["SubjectRefError", "collect_subject_refs", "resolve_subject_refs"]

#: ``{{subject.component(role=<role>).<accessor>}}`` — a specific component.
_COMPONENT_RE = re.compile(
    r"\{\{\s*subject\.component\(\s*role\s*=\s*([A-Za-z0-9_.\-]+)\s*\)\.([A-Za-z]+)\s*\}\}"
)
#: ``{{subject.segment.<accessor>}}`` — the extent of an asset-segment subject.
_SEGMENT_RE = re.compile(r"\{\{\s*subject\.segment\.([A-Za-z]+)\s*\}\}")
#: ``{{subject.<accessor>}}`` — the subject itself or its primary component.
_SUBJECT_RE = re.compile(r"\{\{\s*subject\.([A-Za-z]+)\s*\}\}")

#: Accessors that read the subject as a whole.
_SUBJECT_ACCESSORS = frozenset(
    {"assetId", "representationId", "purpose", "structure", "componentCount", "pinnedVersions"}
)
#: Accessors that read an asset segment's extent.
_SEGMENT_ACCESSORS = frozenset({"startMs", "endMs", "durationMs", "extent"})
#: Accessors that read one component.
_COMPONENT_ACCESSORS = frozenset({"url", "uri", "role", "kind", "format", "componentId"})


class SubjectRefError(ValueError):
    """A ``{{subject.*}}`` reference names something that does not exist."""


def _subject_value(subject: ResolvedSubject, accessor: str) -> Any:
    if accessor == "assetId":
        return subject.asset_id
    if accessor == "representationId":
        return subject.representation_id
    if accessor == "purpose":
        return subject.purpose
    if accessor == "structure":
        return subject.structure
    if accessor == "componentCount":
        return len(subject.components)
    if accessor == "pinnedVersions":
        return dict(subject.pinned_versions)
    raise SubjectRefError(
        f"unknown subject accessor {accessor!r}; "
        f"expected one of {', '.join(sorted(_SUBJECT_ACCESSORS | _COMPONENT_ACCESSORS))}"
    )


def _segment_value(subject: ResolvedSubject, accessor: str) -> Any:
    """Resolve ``{{subject.segment.<accessor>}}``.

    Raises when the run's subject is a WHOLE asset: a config written for a segment and
    launched on an asset would otherwise hand a node ``startMs=0`` and have it trim
    nothing while reporting success.
    """
    if accessor not in _SEGMENT_ACCESSORS:
        raise SubjectRefError(
            f"unknown segment accessor {accessor!r}; "
            f"expected one of {', '.join(sorted(_SEGMENT_ACCESSORS))}"
        )
    if subject.segment is None:
        raise SubjectRefError(
            f"config references {{{{subject.segment.{accessor}}}}} but this run's subject is "
            f"the whole asset {subject.asset_id!r}, not a segment; launch it on an asset "
            "segment or remove the reference"
        )
    if accessor == "extent":
        return dict(subject.segment)
    window = subject.segment_window_ms()
    if window is None:
        raise SubjectRefError(
            f"{{{{subject.segment.{accessor}}}}} needs a time-based extent; this subject's "
            f"extent kind is {subject.segment.get('kind')!r} — read "
            "{{subject.segment.extent}} instead"
        )
    start_ms, end_ms = window
    if accessor == "startMs":
        return start_ms
    if accessor == "endMs":
        return end_ms
    return end_ms - start_ms


def _component_value(subject: ResolvedSubject, component: Any, accessor: str) -> Any:
    if accessor == "url":
        return subject.url(component.component_id)
    if accessor == "uri":
        return component.uri
    if accessor == "role":
        return component.role
    if accessor == "kind":
        return component.kind
    if accessor == "format":
        return component.format
    if accessor == "componentId":
        return component.component_id
    raise SubjectRefError(
        f"unknown component accessor {accessor!r}; "
        f"expected one of {', '.join(sorted(_COMPONENT_ACCESSORS))}"
    )


def _resolve_one(subject: ResolvedSubject, accessor: str) -> Any:
    """Resolve a bare ``{{subject.<accessor>}}``.

    Component accessors fall through to the PRIMARY component, which is the whole
    point of the primary: a single-file asset reads ``{{subject.url}}`` and a package
    reads the same thing, getting its manifest.
    """
    if accessor in _SUBJECT_ACCESSORS:
        return _subject_value(subject, accessor)
    if accessor in _COMPONENT_ACCESSORS:
        return _component_value(subject, subject.primary(), accessor)
    return _subject_value(subject, accessor)  # raises with the full accessor list


def _resolve_component_ref(subject: ResolvedSubject, role: str, accessor: str) -> Any:
    matches = subject.by_role(role)
    if not matches:
        available = ", ".join(sorted(c.role for c in subject.components)) or "(none)"
        raise SubjectRefError(
            f"asset {subject.asset_id!r} has no component with role {role!r}; "
            f"available roles: {available}"
        )
    if len(matches) > 1:
        spelled = ", ".join(sorted(c.role for c in matches))
        raise SubjectRefError(
            f"role {role!r} matches {len(matches)} components on asset "
            f"{subject.asset_id!r} ({spelled}); name one exactly"
        )
    return _component_value(subject, matches[0], accessor)


def _substitute(value: str, subject: ResolvedSubject) -> Any:
    """Substitute every subject reference in one string.

    A string that is EXACTLY one reference returns the raw typed value (so
    ``componentCount`` stays an int); a string with surrounding text interpolates.
    """
    whole = _COMPONENT_RE.fullmatch(value.strip())
    if whole is not None:
        return _resolve_component_ref(subject, whole.group(1), whole.group(2))
    whole = _SEGMENT_RE.fullmatch(value.strip())
    if whole is not None:
        return _segment_value(subject, whole.group(1))
    whole = _SUBJECT_RE.fullmatch(value.strip())
    if whole is not None:
        return _resolve_one(subject, whole.group(1))

    def _component_sub(match: re.Match[str]) -> str:
        return str(_resolve_component_ref(subject, match.group(1), match.group(2)))

    def _segment_sub(match: re.Match[str]) -> str:
        return str(_segment_value(subject, match.group(1)))

    def _subject_sub(match: re.Match[str]) -> str:
        return str(_resolve_one(subject, match.group(1)))

    # Segment first: ``{{subject.segment.startMs}}`` must not be read as the bare
    # accessor ``segment`` by the subject pattern.
    return _SUBJECT_RE.sub(
        _subject_sub, _SEGMENT_RE.sub(_segment_sub, _COMPONENT_RE.sub(_component_sub, value))
    )


def _walk(node: Any, subject: ResolvedSubject) -> Any:
    if isinstance(node, str):
        return _substitute(node, subject) if "{{" in node else node
    if isinstance(node, dict):
        return {key: _walk(value, subject) for key, value in node.items()}
    if isinstance(node, list):
        return [_walk(item, subject) for item in node]
    return node


def collect_subject_refs(config: dict[str, Any]) -> bool:
    """Whether ``config`` contains any ``{{subject.*}}`` reference.

    Lets the middleware skip subject resolution entirely for a node that declares no
    subject and references none — the cheap path stays cheap.
    """
    serialized = repr(config)
    return bool(
        _SUBJECT_RE.search(serialized)
        or _SEGMENT_RE.search(serialized)
        or _COMPONENT_RE.search(serialized)
    )


def resolve_subject_refs(
    config: dict[str, Any],
    subject: ResolvedSubject | None,
) -> dict[str, Any]:
    """Return a copy of ``config`` with every ``{{subject.*}}`` reference resolved.

    Args:
        config: The node's resolved configuration.
        subject: The resolved subject, or ``None`` when the run has none.

    Raises:
        SubjectRefError: A reference names an unknown accessor or an absent role, or
            the config references the subject while the run has none. That last case
            is the one worth being strict about: it means a pipeline was authored to
            act on an asset and launched without one, and the alternative to failing
            here is a node fed the literal string ``{{subject.url}}``.
        SubjectUnavailableError: The subject exists but could not be resolved to bytes
            (propagated from the accessor, already typed).
    """
    if not collect_subject_refs(config):
        return config
    if subject is None:
        raise SubjectRefError(
            "config references {{subject.*}} but this run has no subject asset; "
            "either launch it on an asset or remove the reference"
        )
    return _walk(config, subject)
