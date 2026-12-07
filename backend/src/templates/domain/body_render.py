"""Rendering a published resource body into a destination payload — pure, no AWS.

**One function, two callers, which is the point.** The import task builds the create
payload here, and the update planner reconstructs a *past* payload here, replaying
the same code against an older release. If these were two implementations the whole
three-way reconcile would rest on the belief that they agree — and the moment they
drifted, the planner would compute a "tenant drift" that was really its own
rendering difference, and then either refuse a clean update or, worse, resolve a
conflict that did not exist.

The update-planner design calls this the load-bearing insight, and it is worth
restating why it holds rather than assuming it:

* the originating job froze ``run_parameters.variables`` and, per resource, its
  ``resolved_version`` and ``source_resource_id``;
* the artifact for that ``(resource_id, version)`` is immutable in S3 **and** its
  release row is immutable in DynamoDB — both stores refuse a rewrite;
* rendering is a pure function of (snapshot, variables, bindings, sibling ids).

So the payload sent months ago is recomputable today. That is only true while
rendering is a *function*; the moment it reads ambient state — a clock, an
environment variable, a live catalog lookup — the past stops being reconstructible
and the planner can offer nothing better than replace-or-nothing.

**Verification, not trust**. The bytes are checked against the
release's recorded ``checksum_sha256`` before anything is rendered from them. This
was previously *claimed* by ``_build_create_body``'s docstring and not implemented:
the field was read from the catalog row and never compared. A silent difference
there would be an unnoticed change in what a tenant received; for an update it
would be worse, because the reconstruction is the *base* of a three-way merge and a
wrong base makes every field verdict wrong in a plausible-looking way.

"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from domain.bindings import inject_bindings, resolve_requirements
from domain.manifests import decode_resource_body
from domain.resource_refs import resolve_resource_refs
from domain.substitution import substitute

__all__ = [
    "ChecksumMismatchError",
    "RenderInputs",
    "body_checksum",
    "render_destination_body",
    "resolve_display_variables",
    "verify_snapshot",
]


class ChecksumMismatchError(Exception):
    """A stored snapshot does not hash to what its release row recorded.

    Deliberately **not** a ``TEMPLATE-NNN`` domain error. It is not a user-facing
    refusal with a remedy — it means the two immutable stores disagree, which is a
    platform integrity fault. Each caller decides what that means for it: an import
    fails the resource, and the update planner marks it ``REFUSED`` and never
    merges, because a wrong base produces confident wrong answers rather
    than visible failures.
    """


def body_checksum(body: bytes) -> str:
    """SHA-256 hex of a snapshot's bytes.

    The same digest the artifact store computes when it writes the object, over the
    same input: the raw bytes, before any decoding. Hashing the *decoded* structure
    instead would make the digest depend on the decoder, so a JSON round-trip that
    reordered keys would read as tampering.
    """
    return hashlib.sha256(body).hexdigest()


def verify_snapshot(body: bytes, expected_checksum: str | None, *, ref: str) -> None:
    """Refuse a snapshot whose bytes do not match the release's recorded digest.

    An absent ``expected_checksum`` passes. That is a deliberate asymmetry rather
    than an oversight: not every release row carries one (standalone releases seeded
    before the field existed do not), and refusing those would make previously
    working content unimportable to enforce a check there is no data for. What is
    *never* permitted is a recorded digest that disagrees — silence about a missing
    attestation is honest, silence about a failing one is not.

    Raises:
        ChecksumMismatchError: when a digest was recorded and the bytes disagree.
    """
    if not expected_checksum:
        return
    actual = body_checksum(body)
    if actual != expected_checksum:
        raise ChecksumMismatchError(
            f"{ref}: the stored body does not match the checksum recorded on its release "
            f"(expected {expected_checksum[:12]}…, got {actual[:12]}…) — the artifact and "
            "the catalog row disagree, so what this release contains cannot be established"
        )


@dataclass(frozen=True)
class RenderInputs:
    """Everything rendering one resource's payload depends on. Nothing ambient.

    An explicit frozen record rather than a job plus a planned resource, because
    that is what makes replay possible: the update planner constructs one of these
    from the *originating* job and the *old* release to get the base, and another
    from the same variables and the *new* release to get the target. A function that
    took the job would keep reaching for whatever the job says now, and "now" is the
    one thing a reconstruction of the past must not read.
    """

    resource_logical_id: str
    #: The destination domain name (``pipelines``, ``prompts``, …). Domain-level
    #: knowledge — ``DESTINATION_BY_KIND`` already lives in the domain layer.
    destination: str
    source_resource_id: str
    resolved_version: str
    #: The published resource's own name, used as the display-name fallback.
    resource_name: str = ""
    #: The create-body field this destination carries a display name in, read from
    #: the destination spec by the caller. Passed as data so this module stays free
    #: of the infra layer while the difference stays a spec row.
    name_field: str = "name"
    #: The destination names resources with a slug (Agent Skills: lowercase
    #: letters, digits and single hyphens, at most 64), so the chosen display name
    #: is turned into one before it is injected.
    name_slug: bool = False
    #: The release's declared body content type (``application/json`` /
    #: ``application/yaml``), so the decoder parses the snapshot the way the author
    #: wrote it instead of sniffing. Empty on releases published before the field
    #: was recorded; the decoder then falls back to its JSON-else-text sniff.
    content_type: str = ""
    #: The job's resolved variable values.
    variables: Mapping[str, Any] = field(default_factory=dict)
    #: The plan's ``variables`` list — declarations, with ``substitute_into``,
    #: ``has_default``/``default`` and ``declared_by``.
    declared_variables: Sequence[Mapping[str, Any]] = ()
    #: The plan's ``bindings`` list, and the answers supplied for them.
    plan_bindings: Sequence[Mapping[str, Any]] = ()
    binding_choices: Mapping[str, Any] | None = None
    #: Runtime ids of siblings this resource may reference, by logical id.
    sibling_runtime_ids: Mapping[str, str] = field(default_factory=dict)

    @property
    def ref(self) -> str:
        return f"{self.source_resource_id}@{self.resolved_version}"


@dataclass(frozen=True)
class _DisplayVariables:
    """The two display-name sets, which are **not** the same set."""

    #: Every display-name variable in the job. Withheld from every body.
    withheld: frozenset[str]
    #: Only the ones THIS resource declared. Names this resource.
    mine: dict[str, Any]


def resolve_display_variables(
    inputs: RenderInputs, values: Mapping[str, Any] | None = None
) -> _DisplayVariables:
    """Split the job's variables into "withheld from bodies" and "names this one".

    Conflating these was a live bug, and it is subtle enough to be worth keeping the
    reasoning next to the code. The display-name set that must be kept *out of every
    body* is the whole job's; the set that *names a resource* is only what that
    resource declared. When the display name was taken as the first non-empty value
    over the whole job's set, every resource in a multi-resource package took
    whichever came first in dict order: the Sports Review pipeline was created with
    the prompt's ``prompt_display_name`` ("Review System Prompt"), which
    ``POST /pipelines`` rejects on the spaces (``PIPE_004``), and its own
    ``pipeline_name`` was never read at all. A one-resource package cannot show
    this, and every test package was one.
    """
    values = dict(values) if values is not None else _effective_variables(inputs)
    withheld: set[str] = set()
    mine: dict[str, Any] = {}
    for declared in inputs.declared_variables or ():
        name = declared.get("name")
        if not name:
            continue
        if declared.get("substitute_into") != "display_name":
            continue
        withheld.add(name)
        # ``declared_by`` is which resources declared this variable. Absent (older
        # plans, hand-built fixtures) means unscoped — applied here rather than
        # dropped, because dropping it renames the resource to its logical id.
        declared_by = declared.get("declared_by") or declared.get("declaredBy") or ()
        if not declared_by or inputs.resource_logical_id in declared_by:
            mine[name] = values.get(name)
    return _DisplayVariables(withheld=frozenset(withheld), mine=mine)


def _effective_variables(inputs: RenderInputs) -> dict[str, Any]:
    """The job's variables with declared defaults filled in."""
    values = dict(inputs.variables or {})
    for declared in inputs.declared_variables or ():
        name = declared.get("name")
        if name and name not in values and declared.get("has_default"):
            values[name] = declared.get("default")
    return values


def render_destination_body(
    snapshot: bytes,
    inputs: RenderInputs,
    *,
    expected_checksum: str | None = None,
) -> dict[str, Any]:
    """Render one resource's destination payload from its published snapshot.

    The order of operations is load-bearing and is the same order the import has
    always used:

    1. **verify** the snapshot against its recorded checksum;
    2. **decode** by the rule publish-time linting uses — a resource declares its own
       content type, so a snapshot is JSON or it is text. Reading every snapshot as
       JSON is what made every prompt-kind resource unimportable;
    3. **substitute** template variables, into the surface each one declares;
    4. **inject bindings** onto the nodes that asked for them — without this
       the resource lands naming an integration ref with no account behind it;
    5. **rebind sibling references** to the runtime ids their destinations minted.
       Last, so a reference can be assembled by a variable;
    6. **shape** the destination's payload.

    Raises:
        ChecksumMismatchError: the snapshot does not match its release.
        UnresolvedVariableError / UnresolvedResourceReferenceError: propagated from
            substitution and reference resolution — an unresolved token must never
            reach a destination, because what it would mean there is undefined.
    """
    verify_snapshot(snapshot, expected_checksum, ref=inputs.ref)
    body_doc = decode_resource_body(snapshot, inputs.content_type or None)

    # Declared defaults are filled ONCE, here, and the same mapping is handed to the
    # display-variable resolution. Both used to fill them independently with identical
    # logic — two implementations of one rule, which agreed today and had no reason to
    # keep agreeing.
    values = _effective_variables(inputs)
    display = resolve_display_variables(inputs, values)
    body_variables = {k: v for k, v in values.items() if k not in display.withheld}

    resolved = substitute(body_doc, body_variables)
    resolved = inject_bindings(
        resolved,
        inputs.resource_logical_id,
        resolve_requirements(inputs.plan_bindings or (), inputs.binding_choices),
    )
    resolved = resolve_resource_refs(resolved, inputs.sibling_runtime_ids, ref=inputs.ref)

    # A display-name variable with a value wins — that is the whole point of the
    # channel — but only one THIS resource declared.
    declared_name = next(
        (str(value) for value in display.mine.values() if value not in (None, "")), None
    )
    display_name = declared_name or substitute(
        inputs.resource_name or inputs.resource_logical_id, body_variables
    )

    if inputs.name_slug:
        display_name = slug_name(display_name)
    return shape_for_destination(resolved, inputs, display_name=display_name)


def slug_name(name: str) -> str:
    """A display name as an Agent Skills name: ``Asset Triage`` -> ``asset-triage``."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64].strip("-")
    return slug or "skill"


def shape_for_destination(
    resolved: Any, inputs: RenderInputs, *, display_name: str
) -> dict[str, Any]:
    """Wrap a rendered body in the payload shape its destination accepts.

    Split out from :func:`render_destination_body` so the update planner can reshape
    a body it already has without re-verifying and re-substituting — and, more
    importantly, so the *shaping* is one implementation. A base reconstructed with a
    different shape than the create used would show up as drift in every field the
    shapes disagree about, on every resource, forever.
    """
    if inputs.destination == "pipelines":
        # The pipelines routes validate strictly and reject extra inputs, so only the
        # accepted configuration subset travels.
        configuration = (
            {key: resolved[key] for key in ("nodes", "edges", "settings") if key in resolved}
            if isinstance(resolved, dict)
            else {}
        )
        return {
            "name": display_name,
            "description": f"Imported from {inputs.ref}",
            "configuration": configuration,
            # Template lineage, recorded by the destination on the resource it creates.
            "templateId": inputs.source_resource_id,
            "templateVersion": inputs.resolved_version,
        }

    if not inputs.name_field:
        # An EMPTY `name_field` is the explicit declaration that this destination has no
        # display-name surface at all — entity-views is the case: a View Definition's
        # identity is its `entityTypeId` and the document is `additionalProperties: false`
        # at the top level, so there is nothing to inject into and injecting anything is a
        # 400. Its own branch rather than a fall-through, because `{**resolved, "": name}`
        # is a silently malformed body: it produces an empty-string key the destination
        # rejects, and the refusal names the schema rather than this line.
        return resolved if isinstance(resolved, dict) else {"body": resolved}

    # Every other destination takes the authored body AS its payload, and exactly one
    # field is injected: the display name, under the field that destination's contract
    # names. Everything else is the author's — templates holds one field name
    # per destination, not a copy of five other domains' schemas.
    if isinstance(resolved, dict):
        # Injected LAST so the user's chosen name wins.
        return {**resolved, inputs.name_field: display_name}
    # A text body (a prompt authored as markdown) has nowhere to carry the
    # destination's own fields, so it travels under ``body``. A destination whose
    # contract has no ``body`` field refuses this — the honest outcome, because the
    # resource is authored in a shape that destination does not accept.
    return {inputs.name_field: display_name, "body": resolved}
