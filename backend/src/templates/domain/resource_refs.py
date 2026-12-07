"""Cross-resource references — one imported resource pointing at another.

A package's resources are not independent. The sports-review pipeline invokes the
review prompt; the review prompt conforms to the review schema. The author cannot
write those targets down, because the thing being pointed at does not exist until
the import creates it and the destination mints its id (a prompt id is a
service-generated ULID — not caller-supplied, not derivable). So the manifest
names the resource by its **plan logical id** and the engine substitutes the real
runtime id once that resource has landed.

**The syntax is ``{{ref:<logical-id>}}``, and the ``ref:`` prefix is the whole
discriminator.** Three reference systems share these bodies and must not be
confused:

* ``${name}`` — a TEMPLATE variable, substituted at import by ``substitution``.
* ``{{...}}`` — the DESTINATION's own render-time syntax. Templates must never
  substitute these. Two distinct dialects live in here: a Prompts/Agents render
  variable (``{{max_words}}``) and a pipeline node-output path
  (``{{nodes.analyze_image.output.analysis}}``).
* ``{{ref:some.logical.id}}`` — a cross-resource reference, resolved here.

An earlier version of this module used *dottedness* as the discriminator, on the
reasoning that a destination render variable is a bare identifier and so can never
contain a dot. That is true of Prompts and Agents and false of pipeline node
configuration, which is nothing but dotted paths — so the rule quietly claimed
every ``{{nodes.x.output.y}}`` in every real pipeline body as a cross-resource
reference, and would have refused every package containing a working pipeline. An
explicit prefix cannot make that mistake: no destination templating dialect in this
platform puts a colon inside ``{{}}``, and a prefix is visible to a reader instead
of depending on a property of the token.

**An unresolved reference is a failure, never a pass-through.** A pipeline created
with a literal ``"{{ref:prompt.review.system}}"`` in a node config is broken in a way
nothing downstream reports: it deploys, it runs, and it fails at execution against
a prompt id that is not an id. Refusing the create records ``TEMPLATE-017`` on
that one resource and leaves the rest of the job intact — which is the outcome the
user can actually act on. The prefix is what makes that refusal safe: only a token
that *asked* to be a reference is held to resolving.

"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

from domain.errors import InvalidManifestError

__all__ = [
    "RESOURCE_REF_PATTERN",
    "UnresolvedResourceReferenceError",
    "blocking_dependencies",
    "resolve_resource_refs",
    "resource_ref_names",
    "validate_resource_refs_declared",
]

#: A cross-resource reference: ``{{ref:<logical-id>}}``. The ``ref:`` prefix is
#: required and is the discriminator — it is what keeps a destination's own
#: ``{{max_words}}`` and ``{{nodes.analyze.output.analysis}}`` out of this
#: substitution entirely. A logical id may be dotted or not.
RESOURCE_REF_PATTERN = re.compile(
    r"\{\{\s*ref:\s*([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*)\s*\}\}"
)


class UnresolvedResourceReferenceError(InvalidManifestError):
    """A body references a resource whose runtime id is not known.

    Carries ``TEMPLATE-004``'s manifest-invalid semantics, which is right for the two
    causes that *are* authoring faults: a logical id the package does not declare, and a
    dependency the manifest failed to declare (so the planner ordered it after its
    consumer).

    It is **wrong** for the third cause — a declared dependency that failed — and
    ``missing`` is carried so the caller can tell them apart. See
    :func:`blocking_dependencies` and ``DependencyNotCreatedError``.
    """

    def __init__(self, message: str, missing: Iterable[str] = ()) -> None:
        super().__init__(message)
        #: The referenced logical ids that had no runtime id, sorted.
        self.missing: tuple[str, ...] = tuple(missing)


def blocking_dependencies(
    missing: Iterable[str],
    *,
    resource_statuses: Mapping[str, str],
    unattempted_statuses: frozenset[str],
) -> tuple[str, ...]:
    """Which of ``missing`` are a *failed dependency* rather than a manifest fault.

    A referenced resource that is in the plan and whose creation ended in one of
    ``unattempted_statuses`` did not land, and this consumer therefore had nothing to
    substitute. That is not an authoring error: the dependency was declared, the planner
    ordered it first, and it failed on its own account.

    Deliberately keyed on the dependency's **recorded status** rather than on plan levels.
    Level ordering answers "was this declared", and a manifest can be correct on that axis
    and still produce an unresolvable reference — which is exactly the case being
    separated out. A name absent from ``resource_statuses`` altogether is *not* returned:
    it is not in the plan, which is an authoring error and keeps ``TEMPLATE-004``.
    """
    return tuple(
        sorted(
            name
            for name in missing
            if name in resource_statuses and resource_statuses[name] in unattempted_statuses
        )
    )


def resource_ref_names(body: Any) -> set[str]:
    """Every cross-resource reference a body makes, by logical id."""
    if isinstance(body, str):
        return set(RESOURCE_REF_PATTERN.findall(body))
    try:
        serialized = json.dumps(body)
    except (TypeError, ValueError):
        serialized = str(body)
    return set(RESOURCE_REF_PATTERN.findall(serialized))


def resolve_resource_refs(body: Any, runtime_ids: Mapping[str, str], *, ref: str = "") -> Any:
    """Replace every ``{{logical.id}}`` with that resource's runtime id.

    Substitution is **type-preserving in the same way ``substitution`` is**: a
    string that is exactly one reference becomes the id, and a reference embedded
    in surrounding text interpolates. Since a runtime id is always a string both
    cases produce a string, but the distinction is kept so this reads the same as
    its sibling module rather than looking accidentally simpler.

    Args:
        body: The authored (already variable-substituted) create document.
        runtime_ids: ``{resource_logical_id: runtime_resource_id}`` for resources
            this job has already created.
        ref: Identifier used in error messages.

    Raises:
        UnresolvedResourceReferenceError: A referenced logical id has no runtime
            id. Either it is not in the plan (an authoring error) or it has not
            been created yet (a dependency the manifest failed to declare, so the
            planner ordered it after its consumer).
    """
    referenced = resource_ref_names(body)
    if not referenced:
        return body

    missing = sorted(name for name in referenced if not runtime_ids.get(name))
    if missing:
        raise UnresolvedResourceReferenceError(
            f"{ref or 'body'} references resources with no runtime id yet: "
            + ", ".join(missing)
            + ". Declare a `depends_on`/`references` dependency on each so it is "
            "created first, or correct the logical id.",
            missing=missing,
        )

    return _substitute(body, runtime_ids)


def _substitute(node: Any, runtime_ids: Mapping[str, str]) -> Any:
    """Walk the document, replacing references in every string it contains."""
    if isinstance(node, str):
        return _substitute_text(node, runtime_ids)
    if isinstance(node, dict):
        return {key: _substitute(value, runtime_ids) for key, value in node.items()}
    if isinstance(node, list):
        return [_substitute(value, runtime_ids) for value in node]
    return node


def _substitute_text(text: str, runtime_ids: Mapping[str, str]) -> str:
    whole = RESOURCE_REF_PATTERN.fullmatch(text.strip())
    if whole is not None:
        return runtime_ids[whole.group(1)]
    return RESOURCE_REF_PATTERN.sub(lambda m: runtime_ids[m.group(1)], text)


def validate_resource_refs_declared(
    body: Any, declared_logical_ids: Iterable[str], *, ref: str = ""
) -> None:
    """Publish-time gate: every reference must name a resource the import will plan.

    The import-time resolution above fails a resource that references something
    unresolvable, which is the right runtime behaviour but the wrong *moment* — by
    then the author is long gone and a user is watching an import fail. A typo'd
    logical id is knowable at publish, so it is refused there (``TEMPLATE-004``).

    ``declared_logical_ids`` is what the plan will hold under a name: for a standalone
    resource, the ``ref`` of each of its own dependencies (what the plan loader pulls in
    under that name); for a package, its members' logical ids plus the refs of the
    dependencies its members bring with them.
    """
    declared = set(declared_logical_ids)
    unknown = sorted(name for name in resource_ref_names(body) if name not in declared)
    if unknown:
        raise InvalidManifestError(
            f"{ref or 'body'} references resource logical ids nothing declares: "
            + ", ".join(unknown)
            + f". Declared: {sorted(declared) or '(none)'}. Declare a dependency with "
            "`ref: <logical id>` on the resource that satisfies each one.",
            field="body",
        )
