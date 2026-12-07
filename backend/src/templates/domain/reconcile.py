"""Three-way reconcile — what the author changed, what the tenant changed, pure.

Two orthogonal questions, and **conflating them is the classic error** the update
planner design names:

* **template diff** = ``base → target``. What the *author* changed. Computed from two
  immutable artifacts, so it is identical for every tenant and cacheable per
  ``(resource_id, from_version, to_version)``.
* **tenant drift** = ``base → theirs``. What the *tenant* changed.

``modification_verdict`` (:mod:`domain.rollback`) already answers "has this changed"
from a timestamp. That is enough to decide whether deleting is safe and nowhere near
enough to decide whether the author's change and the tenant's change collide — for
that the planner needs *which fields*, which is what this module produces.

Four things here are decisions rather than mechanics, and each one is the difference
between a reconcile that is safe and one that merely looks plausible:

**1. The comparison is scoped to what the template governs.** A destination's item
route returns its own full representation — ids, timestamps, statuses, revision
counters, defaults it filled in. None of that is tenant drift, and a naive
field-by-field diff reports all of it, drowning the real signal. So only the leaf
paths present in ``base`` or ``target`` are compared: those are the paths the update
would write, and drift anywhere else is genuinely none of the planner's business.

**2. Keys are normalised, because the two sides do not speak the same case.** ``base``
is what templates *sent* (an author's ``snake_case`` body plus the camelCase fields
the engine injects); ``theirs`` is what the destination *returns*, which is camelCase
by platform convention. Compared verbatim, every multi-word field on every resource
reads as drift. Normalising to one case is what makes the diff mean anything.

**3. Lists are matched by identity where the items have one.** A pipeline's ``nodes``
and a schema's ``fields`` are keyed collections that happen to serialise as arrays.
Diffed positionally, inserting one node at the front reports every subsequent node as
changed — and the resulting "conflict" would be entirely an artifact of the diff.

**4. A governed path the item route did not return is *unobservable*, not unchanged.**
This is the honest half. ``GET`` on a destination does not necessarily round-trip what
``POST`` accepted (a prompt's body lives behind its draft route, not on the item), and
treating a field that simply was not echoed as "the tenant left it alone" would let a
merge overwrite an edit nobody looked at. So unobservable paths are reported, and a
resource whose *template-changed* paths are unobservable is **not mergeable** — it is
restricted to replace-or-refuse, exactly as the design requires of the weaker signal.

Implements: prerequisite 3 — structural drift and the three-way lattice
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

__all__ = [
    "ChangeKind",
    "FieldChange",
    "FieldConflict",
    "ReconcileResult",
    "Verdict",
    "diff_documents",
    "is_layout_path",
    "leaf_paths",
    "normalize_document",
    "reconcile",
    "set_leaves",
    "tenant_layout",
    "unwrap_envelope",
]

#: Keys that identify an item inside a list, in preference order.
#:
#: Every one of these is a real identity field on content this service imports: a
#: pipeline node carries ``instance_id``, an edge carries ``id``, a schema field
#: carries ``field_id``. ``name`` is last and is a genuine fallback — it is an
#: identity for a field or a node only because nothing else is available, and a
#: renamed item will read as a remove plus an add.
_IDENTITY_KEYS: tuple[str, ...] = (
    "instance_id",
    "field_id",
    "node_id",
    "step_id",
    "id",
    "ref",
    "name",
)

#: Fields no destination's representation shares with a create payload, and which
#: therefore must never be read as tenant drift. Normalised spelling.
#:
#: A denylist *in addition to* the governed-path scoping, because a create payload can
#: legitimately contain a field with one of these names — ``templates`` sends
#: ``template_id``/``template_version`` on a pipeline for template lineage, and the
#: destination echoes them back changed in shape. Comparing them produces drift on
#: every pipeline, forever, from a field the tenant cannot even see.
_SERVER_OWNED_LEAVES: frozenset[str] = frozenset(
    {
        "created_at",
        "updated_at",
        "created_by",
        "updated_by",
        "current_version",
        "edit_revision",
        "version",
        "status",
        "revision",
        "tenant_id",
        "etag",
    }
)


class ChangeKind(StrEnum):
    """What happened to one leaf path between two documents."""

    ADDED = "added"
    REMOVED = "removed"
    CHANGED = "changed"


class Verdict(StrEnum):
    """The three-way lattice's per-path answer.

    Closed, and the two that are *not* conflicts are the interesting ones:
    ``KEEP_TENANT`` is a silent, correct outcome — a tenant edit to a field the author
    did not touch is not a collision and must never be surfaced as one — and
    ``CONVERGED`` is the case where both sides moved to the same value, which is a
    no-op rather than a conflict.
    """

    #: Neither side moved.
    UNCHANGED = "unchanged"
    #: Only the author moved. The update's whole point.
    APPLY = "apply"
    #: Only the tenant moved. Kept, silently.
    KEEP_TENANT = "keep_tenant"
    #: Both moved, to the same value.
    CONVERGED = "converged"
    #: Both moved, differently. **Never auto-resolved**.
    CONFLICT = "conflict"
    #: The author moved a path the destination did not report, so whether the tenant
    #: also moved it is unknown. Never merged.
    UNOBSERVABLE = "unobservable"


@dataclass(frozen=True)
class FieldChange:
    """One leaf path that differs between two documents."""

    path: str
    before: Any = None
    after: Any = None
    kind: str = ChangeKind.CHANGED.value

    def to_api_response(self) -> dict[str, Any]:
        return {"path": self.path, "before": self.before, "after": self.after, "kind": self.kind}


@dataclass(frozen=True)
class FieldConflict:
    """One leaf path both the author and the tenant changed, differently.

    Carries all three values because a user choosing between ``take_theirs`` and
    ``keep_mine`` is choosing between two specific values and needs to see both, plus
    the common ancestor that explains why this is a collision at all.
    """

    path: str
    base: Any = None
    theirs: Any = None
    target: Any = None

    def to_api_response(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "base": self.base,
            "theirs": self.theirs,
            "target": self.target,
        }


@dataclass(frozen=True)
class ReconcileResult:
    """The full answer for one resource. Everything the plan needs and nothing more."""

    template_changes: tuple[FieldChange, ...] = ()
    tenant_drift: tuple[FieldChange, ...] = ()
    conflicts: tuple[FieldConflict, ...] = ()
    #: Paths both sides moved to the same value — applied as a no-op, reported so a
    #: reviewer can see the update is smaller than the raw diff suggests.
    converged: tuple[str, ...] = ()
    #: Governed paths the destination's item route did not report.
    unobservable: tuple[str, ...] = ()
    #: Per-path verdicts, for anything that wants to explain a decision.
    verdicts: Mapping[str, str] = field(default_factory=dict)

    @property
    def has_drift(self) -> bool:
        return bool(self.tenant_drift)

    @property
    def blocked(self) -> bool:
        """Whether this resource cannot proceed without a human choice."""
        return bool(self.conflicts)

    @property
    def mergeable(self) -> bool:
        """Whether a field-level merge is defensible for this resource.

        ``False`` when the author changed a path the destination did not report: a
        merge there would write over a value nobody was able to look at. Such a
        resource is restricted to ``take_theirs`` / ``keep_mine``, which
        is the whole reason the weaker signal is still worth having.
        """
        return not self.unobservable

    @property
    def is_noop(self) -> bool:
        """Whether the update would change nothing at this destination."""
        return not self.template_changes or all(
            self.verdicts.get(change.path) in {Verdict.CONVERGED.value, Verdict.KEEP_TENANT.value}
            for change in self.template_changes
        )


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------


def _to_snake(key: str) -> str:
    """``camelCase`` → ``snake_case`` for one key.

    Duplicated from ``shared_utilities.api_helpers`` on purpose. That module is the
    API boundary's converter and it imports the Powertools event handler, which a
    domain module must not depend on. Eight lines of key rewriting is a smaller cost
    than a domain layer that drags a web framework behind it, and a parity test keeps
    the two honest.
    """
    out: list[str] = []
    for index, char in enumerate(key):
        if char.isupper() and index > 0 and not key[index - 1].isupper():
            out.append("_")
        out.append(char.lower())
    return "".join(out)


def normalize_document(value: Any) -> Any:
    """Recursively normalise dict keys so the two sides can be compared at all.

    ``base`` is what templates sent — an author's ``snake_case`` body plus the
    camelCase fields the engine injects. ``theirs`` is what the destination returns,
    camelCase by platform convention. Without this every multi-word field reads as
    drift on every resource.
    """
    if isinstance(value, Mapping):
        return {_to_snake(str(k)): normalize_document(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize_document(item) for item in value]
    return value


def unwrap_envelope(payload: Any) -> Any:
    """Strip the platform's ``{data, meta}`` response envelope, if present.

    ``observe()`` returns a response body, and every Media Lake route wraps its
    resource in ``data``. Diffing the envelope would report ``meta.request_id`` as a
    changed field on every single comparison.
    """
    if isinstance(payload, Mapping) and "data" in payload and isinstance(payload["data"], Mapping):
        return payload["data"]
    return payload


# ---------------------------------------------------------------------------
# Diffing
# ---------------------------------------------------------------------------


def _identity_of(item: Any) -> str | None:
    """The identity of a list item, if it has one."""
    if not isinstance(item, Mapping):
        return None
    for key in _IDENTITY_KEYS:
        value = item.get(key)
        if isinstance(value, (str, int)) and str(value):
            return f"{key}={value}"
    return None


def _join(prefix: str, part: str) -> str:
    return f"{prefix}.{part}" if prefix else part


def _addressing_tokens(raw: Sequence[str | None]) -> list[str]:
    """One addressing token per list item, **unique within the list**.

    An item with an identity is addressed by it (``instance_id=n1``), which is what stops
    an insertion at the front reporting every later item as changed. An item without one
    falls back to its index.

    The collision case is the reason this is a function rather than an expression at each
    call site. Two items sharing an identity produced the *same* path, and both halves of
    the machinery then quietly used the last one: ``leaf_paths`` overwrote the first
    item's leaves in its output dict, so a change to the shadowed item was **invisible to
    the diff** — an update that silently declines to report a field is the failure class
    this module exists to prevent. Colliding items therefore carry their index as well.

    Only the colliding ones do. A unique identity keeps its bare token, so the stable
    addressing that makes reordering a non-event is untouched.
    """
    from collections import Counter  # noqa: PLC0415 — one call site, kept local

    seen = Counter(token for token in raw if token)
    return [
        f"{token}[{index}]" if token and seen[token] > 1 else (token or f"[{index}]")
        for index, token in enumerate(raw)
    ]


def leaf_paths(document: Any, *, prefix: str = "") -> dict[str, Any]:
    """Flatten a document to ``{path: leaf value}``.

    A leaf is a scalar, an empty container, or a list of scalars. A list of scalars is
    deliberately **one leaf** rather than one per index: order carries meaning in a
    list of strings (a tag list, a set of allowed values), and per-index paths would
    report a reorder as several unrelated changes with no way to see they were one.

    Lists of mappings recurse under their item's identity where they have one
    (``nodes.instance_id=n1.alias``) and under their index where they do not. The
    identity form is what stops an insertion at the front reporting every later item
    as changed.
    """
    out: dict[str, Any] = {}
    if isinstance(document, Mapping):
        if not document:
            out[prefix] = {}
            return out
        for key, value in document.items():
            out.update(leaf_paths(value, prefix=_join(prefix, str(key))))
        return out
    if isinstance(document, (list, tuple)):
        if not document:
            out[prefix] = []
            return out
        if all(not isinstance(item, (Mapping, list, tuple)) for item in document):
            out[prefix] = list(document)
            return out
        tokens = _addressing_tokens([_identity_of(item) for item in document])
        for index, item in enumerate(document):
            out.update(leaf_paths(item, prefix=_join(prefix, tokens[index])))
        return out
    out[prefix] = document
    return out


#: Top-level paths that are template LINEAGE, not tenant-editable content: the engine
#: injects them into a pipeline body and no tenant can change them. Exact top-level
#: paths only — a node's own ``configuration.template_id`` is author content and stays
#: governed. Treating them as governed made every pipeline upgrade report
#: ``template_version`` as unobservable (the GET route echoes it as
#: ``source_template_version``), which withheld ``merge`` on every pipeline conflict
#: and blocked the upgrade baseline from ever advancing.
_LINEAGE_ROOT_PATHS: frozenset[str] = frozenset({"template_id", "template_version"})


def _is_server_owned(path: str) -> bool:
    return path in _LINEAGE_ROOT_PATHS or path.rsplit(".", 1)[-1] in _SERVER_OWNED_LEAVES


def is_layout_path(path: str) -> bool:
    """Whether ``path`` is a canvas node's drawn position (``nodes.<id>.position.*``).

    Layout belongs to the TENANT, never to the template. A position cannot change
    what a pipeline does (it is stripped before compile and is outside the redeploy
    hashes), and the editor auto-organizes an overlapping graph on open, so a
    template's coordinates are only a starting point. Treating them as governed
    content had two bad outcomes: an upgrade silently reset every node a tenant had
    arranged back to the template's coordinates, and an author who re-spaced a
    template turned every tenant's own arrangement into a conflict that blocked the
    upgrade. So layout paths are never template changes, never drift and never
    conflicts; the update worker carries the tenant's positions onto the new body
    (:func:`tenant_layout`).
    """
    parts = path.split(".")
    return any(
        part == "position" and index >= 2 and parts[index - 2] == "nodes"
        for index, part in enumerate(parts)
    )


def tenant_layout(theirs: Any) -> dict[str, Any]:
    """The tenant's node positions as ``{path: value}``, ready for :func:`set_leaves`.

    Read from the destination's current representation (``theirs``, envelope and
    all). Applied to an update body it keeps every node the tenant still has where
    the tenant drew it; a node only the template has keeps the template's position,
    because ``set_leaves`` skips paths the body does not contain.
    """
    leaves = leaf_paths(normalize_document(unwrap_envelope(theirs)))
    return {path: value for path, value in leaves.items() if is_layout_path(path)}


def diff_documents(
    before: Any, after: Any, *, scope: Sequence[str] | None = None
) -> tuple[FieldChange, ...]:
    """Leaf-by-leaf difference between two documents, in stable path order.

    ``scope`` restricts the comparison to a set of paths. Passing the governed set is
    what keeps a destination's own bookkeeping — ids, timestamps, revision counters,
    defaults it filled in — out of the answer.
    """
    left = leaf_paths(normalize_document(before))
    right = leaf_paths(normalize_document(after))
    allowed = set(scope) if scope is not None else set(left) | set(right)

    changes: list[FieldChange] = []
    for path in sorted(allowed):
        if _is_server_owned(path):
            continue
        in_left, in_right = path in left, path in right
        if in_left and in_right:
            if left[path] != right[path]:
                changes.append(
                    FieldChange(
                        path=path,
                        before=left[path],
                        after=right[path],
                        kind=ChangeKind.CHANGED.value,
                    )
                )
        elif in_right:
            changes.append(FieldChange(path=path, after=right[path], kind=ChangeKind.ADDED.value))
        elif in_left:
            changes.append(FieldChange(path=path, before=left[path], kind=ChangeKind.REMOVED.value))
    return tuple(changes)


# ---------------------------------------------------------------------------
# The lattice
# ---------------------------------------------------------------------------


def _shallow_normalized(item: Any) -> Any:
    """Normalise only an item's own keys, for identity lookup during a write.

    :func:`_identity_of` scans ``_IDENTITY_KEYS``, which are ``snake_case``, while the
    document being written is in whatever case the author used. Without this, a node
    keyed ``instanceId`` yields the token ``instanceId=n1`` on the write side and
    ``instance_id=n1`` on the read side, and the two never meet.
    """
    if isinstance(item, Mapping):
        return {_to_snake(str(key)): value for key, value in item.items()}
    return item


def set_leaves(document: Any, values: Mapping[str, Any], *, prefix: str = "") -> Any:
    """Rewrite the leaves at ``values``' paths, addressing them exactly as
    :func:`leaf_paths` does.

    Recomputes each path while walking rather than parsing the path strings, which is
    the whole point: the addressing rules (normalise the key, match a list item by its
    identity, fall back to an index) then cannot disagree between reading and writing.
    Parsing would also be ambiguous — an identity value containing a dot is
    indistinguishable from a path separator.

    Keys are matched on their **normalised** form and written back under their
    **original** one, because the document being rewritten is a destination payload in
    whatever case the author wrote, while the paths come from the normalised comparison
    space.

    A path the document does not contain is silently not written. That is correct for
    the one caller: a merge writes the tenant's value onto *conflicting* paths, and a
    conflict by definition exists on both sides.
    """
    if not values:
        return document
    if isinstance(document, Mapping):
        if not document and prefix in values:
            return values[prefix]
        return {
            key: set_leaves(value, values, prefix=_join(prefix, _to_snake(str(key))))
            for key, value in document.items()
        }
    if isinstance(document, (list, tuple)):
        if not document and prefix in values:
            return values[prefix]
        if all(not isinstance(item, (Mapping, list, tuple)) for item in document):
            return values.get(prefix, list(document))
        # The SAME tokens `leaf_paths` produced, from the same helper. The read and write
        # halves computing them independently is how they come to disagree, and a merge
        # writing `theirs` to a path the diff addressed differently writes it to the
        # wrong item.
        tokens = _addressing_tokens([_identity_of(_shallow_normalized(item)) for item in document])
        return [
            set_leaves(item, values, prefix=_join(prefix, tokens[index]))
            for index, item in enumerate(document)
        ]
    return values.get(prefix, document)


def reconcile(base: Any, theirs: Any, target: Any, *, observed: bool = True) -> ReconcileResult:
    """Apply the three-way lattice to one resource.

    ============== ============== ==========================================
    author changed tenant changed verdict
    ============== ============== ==========================================
    no             no             nothing to do
    yes            no             **apply** — the update's whole point
    no             yes            **keep tenant's**, silently — not a conflict
    yes            yes, same      **converged**, apply as a no-op
    yes            yes, different **conflict** — never auto-resolved
    ============== ============== ==========================================

    ``observed=False`` means the item route did not answer at all — the resource could
    not be read. Every governed path is then unobservable, so nothing is mergeable and
    the caller has only replace-or-refuse. That is reported rather than being turned
    into "no drift", because "we could not look" and "nothing changed" are the two
    readings a merge must never confuse.
    """
    base_leaves = leaf_paths(normalize_document(base))
    target_leaves = leaf_paths(normalize_document(target))
    theirs_leaves = leaf_paths(normalize_document(unwrap_envelope(theirs))) if observed else {}

    governed = sorted(
        path
        for path in (set(base_leaves) | set(target_leaves))
        if not _is_server_owned(path) and not is_layout_path(path)
    )

    template_changes = diff_documents(base, target, scope=governed)
    template_by_path = {change.path: change for change in template_changes}

    drift: list[FieldChange] = []
    conflicts: list[FieldConflict] = []
    converged: list[str] = []
    unobservable: list[str] = []
    verdicts: dict[str, str] = {}

    for path in governed:
        in_base, in_theirs = path in base_leaves, path in theirs_leaves
        author_moved = path in template_by_path

        if not observed:
            # The item route did not answer at all. Nothing about the tenant's copy is
            # known, so every path the author touches is unknown too.
            if author_moved:
                unobservable.append(path)
                verdicts[path] = Verdict.UNOBSERVABLE.value
            continue

        if not in_theirs and not in_base:
            # The author is ADDING this path, and the tenant has never had it. There is
            # no ambiguity here and it is the commonest update there is: nothing could
            # have drifted from a field that did not exist on either side before.
            # Treating it as unobservable — as an earlier reading of this rule did —
            # would make every additive update unmergeable, which is the exact class
            # the design calls safe by construction.
            if author_moved:
                verdicts[path] = Verdict.APPLY.value
            continue

        if not in_theirs:
            # In the base, absent from the destination's representation. **Ambiguous**,
            # between "the tenant removed it" and "this route does not echo it", and
            # guessing either way is worse than admitting it: a wrong "removed" invents
            # a conflict nobody can resolve, a wrong "unchanged" lets a merge overwrite
            # an edit. Only reported where the author is writing there — elsewhere the
            # update will not touch it, so the ambiguity costs nothing.
            #
            # This is why the planner does not rely on structure alone for "did it
            # drift at all": a destination that echoes little would look untouched.
            # The coarse timestamp/revision verdict (``domain.rollback``) answers that
            # question, and this answers *which fields* where it can.
            if author_moved:
                unobservable.append(path)
                verdicts[path] = Verdict.UNOBSERVABLE.value
            continue

        tenant_value = theirs_leaves[path]
        base_value = base_leaves.get(path)
        tenant_moved = (not in_base) or base_value != tenant_value
        if tenant_moved:
            drift.append(
                FieldChange(
                    path=path,
                    before=base_value,
                    after=tenant_value,
                    kind=ChangeKind.CHANGED.value if in_base else ChangeKind.ADDED.value,
                )
            )

        if not author_moved and not tenant_moved:
            verdicts[path] = Verdict.UNCHANGED.value
        elif author_moved and not tenant_moved:
            verdicts[path] = Verdict.APPLY.value
        elif tenant_moved and not author_moved:
            verdicts[path] = Verdict.KEEP_TENANT.value
        elif tenant_value == template_by_path[path].after:
            converged.append(path)
            verdicts[path] = Verdict.CONVERGED.value
        else:
            conflicts.append(
                FieldConflict(
                    path=path,
                    base=base_value,
                    theirs=tenant_value,
                    target=template_by_path[path].after,
                )
            )
            verdicts[path] = Verdict.CONFLICT.value

    return ReconcileResult(
        template_changes=template_changes,
        tenant_drift=tuple(drift),
        conflicts=tuple(conflicts),
        converged=tuple(converged),
        unobservable=tuple(unobservable),
        verdicts=verdicts,
    )
