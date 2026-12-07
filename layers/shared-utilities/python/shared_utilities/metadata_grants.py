"""Metadata per-action grant vocabulary and matching — pure Python, no AWS.

Schema Service ("`metadata_grants` on permission sets"). A permission set
may carry **metadata grants**: per-action rights to write/promote/rollback
versioned metadata within named namespaces, optionally narrowed to specific
scopes (asset/entity/relationship/collection). This module is the single source
of truth for:

* the 3-action vocabulary (:data:`METADATA_ACTIONS`);
* the scope vocabulary (:data:`METADATA_SCOPES`);
* the grant shape (:class:`MetadataGrant`) and its author-time validation
  (:func:`validate_metadata_grants`);
* the pure decision function (:func:`grants_allow`) that scope owners
  (Asset/Entity write paths, promote/rollback, Schema's ``?effective=true``)
  and any future filter compiler evaluate — one vocabulary, one matcher, no
  drift.

It is a deliberate sibling of :mod:`shared_utilities.pipeline_grants`: same
conventions (``InternalModel``, deny-by-default absolute, wildcard target),
different plane. It lives in the core ``shared_utilities`` layer — NOT in a
feature domain — because per-domain Lambda layers package each domain's
``domain``/``infra`` as bare top-level packages, so the Asset/Entity/Schema
Lambdas cannot import the permissions domain package (and vice versa). Every
domain imports THIS module instead.

Cedar forward-compatibility
----------------------------------------------------
The action names are **exactly** ``write`` / ``promote`` / ``rollback`` so the
future AVP/Cedar phase swaps the *decision engine*, not the vocabulary. A grant
translates 1:1 to a Cedar ``permit`` on ``Action::"{scope}:metadata_{action}"``
conditioned on ``context.namespace``; ``namespaces: ["*"]`` translates to a
policy with no namespace condition; the deny-by-default matcher maps to Cedar's
default-deny + tenant first-forbid. Do not rename these actions.

Semantics (deny-by-default absolute):

* A grant confers its listed actions on the namespaces it targets — by name or
  via the ``"*"`` namespace wildcard (every namespace in the tenant).
* No action is implicit: an action is allowed iff a grant names it. No grant →
  no access.
* **Strict tenant binding:** a grant only ever authorizes a
  resource in the *same* tenant as the permission set that carries it. The
  matcher returns ``False`` whenever ``grant_tenant_id != resource_tenant_id``,
  regardless of the grants — pinned by a cross-tenant deny test.
* **Scope narrowing:** a grant with ``scopes=None`` (absent) covers every
  scope; a grant listing ``scopes`` covers only those.
* **Collection hard-deny (scaffolding):** ``scope == "collection"``
  is HARD-DENIED here regardless of any grant, until the collections
  workstream activates it. This keeps dormant collection support provably
  unreachable through the shared matcher.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from shared_utilities.models import InternalModel

# ---------------------------------------------------------------------------
# Action vocabulary — the 3 governed metadata actions. Named
# identically to the future Cedar actions (addendum) — do NOT rename.
# ---------------------------------------------------------------------------

METADATA_ACTIONS: frozenset[str] = frozenset({"write", "promote", "rollback"})

# ---------------------------------------------------------------------------
# Scope vocabulary — the metadata-hosting planes. ``collection`` is defined
# here (so grants can be authored forward-compatibly) but HARD-DENIED by the
# matcher until the collections workstream flips it.
# ---------------------------------------------------------------------------

METADATA_SCOPES: frozenset[str] = frozenset({"asset", "entity", "relationship", "collection"})

#: Scopes that are DORMANT — the matcher hard-denies them regardless of grants
#: until their workstream activates. ``collection`` is dormant-deny scaffolding.
DORMANT_SCOPES: frozenset[str] = frozenset({"collection"})

#: Namespace wildcard — a grant with this in ``namespaces`` targets every
#: namespace in the tenant. This is how the default (system) permission sets
#: provide plain role-level grants (``namespaces: ["*"]``).
NAMESPACE_WILDCARD = "*"

# Authoring bounds. These are intentionally generous: a permission set may model
# hundreds of grant clauses and thousands of namespaces, but a single request may
# not create unbounded validation work or an unbounded DynamoDB item.
MAX_METADATA_GRANTS = 500
MAX_NAMESPACES_PER_GRANT = 1_000
MAX_UNIQUE_NAMESPACES = 10_000


class MetadataGrant(InternalModel):
    """One per-action grant over a set of metadata namespaces.

    ``actions`` is a non-empty subset of :data:`METADATA_ACTIONS`. ``namespaces``
    is a non-empty list of namespace names (normalized strings) or the ``"*"``
    wildcard. ``scopes`` is optional: ``None`` (absent) means the grant covers
    every scope; a list narrows it to those scopes (subset of
    :data:`METADATA_SCOPES`).
    """

    actions: list[str] = Field(default_factory=list)
    namespaces: list[str] = Field(default_factory=list)
    scopes: list[str] | None = None


def is_prefix_entry(namespace: str) -> bool:
    """Whether a grant entry is a **prefix** entry.

    A prefix entry ends ``.*`` — ``acme.editorial.*``. The global wildcard ``*`` is
    **not** a prefix entry: it is its own case, and folding the two together would make
    ``*`` a prefix of everything and quietly change what the existing wildcard means.
    """
    return namespace.endswith(".*") and namespace != NAMESPACE_WILDCARD


def prefix_of(namespace: str) -> str:
    """The dotted prefix a prefix entry covers, without the trailing ``.*``."""
    return namespace[: -len(".*")]


def namespace_under_prefix(namespace: str, entry: str) -> bool:
    """Whether ``namespace`` falls under prefix ``entry``.

    Matches on a **dot boundary**, so ``acme.editorial.*`` covers
    ``acme.editorial.news`` and does **not** cover ``acme.editorialarchive``. A bare
    ``startswith`` would grant the second, and the two names are one character apart —
    which is the sort of over-grant nobody reviewing the permission set would spot.

    The prefix itself is covered: ``acme.editorial.*`` includes ``acme.editorial``.
    Excluding it would mean an admin who wants both has to list the exact name *and* the
    prefix, and the natural reading of the entry is that the subtree includes its root.
    """
    if not is_prefix_entry(entry):
        return False
    prefix = prefix_of(entry)
    return namespace == prefix or namespace.startswith(prefix + ".")


def validate_metadata_grants(grants: list[MetadataGrant] | list[dict[str, Any]]) -> None:
    """Author-time validation of a permission set's metadata grants.

    Raises:
        ValueError: When a grant names an unknown action, has no actions, has no
            namespaces, carries an empty/unnormalized namespace name, lists an
            unknown scope, or carries a malformed prefix entry.
    """
    for i, raw in enumerate(grants):
        grant = raw if isinstance(raw, MetadataGrant) else MetadataGrant.model_validate(raw)
        if not grant.actions:
            raise ValueError(f"metadata_grants[{i}]: at least one action is required")
        unknown_actions = [a for a in grant.actions if a not in METADATA_ACTIONS]
        if unknown_actions:
            raise ValueError(
                f"metadata_grants[{i}]: unknown action(s) {unknown_actions!r}. "
                f"Valid actions: {sorted(METADATA_ACTIONS)}."
            )
        if not grant.namespaces:
            raise ValueError(
                f"metadata_grants[{i}]: a grant must target at least one namespace name (or '*')"
            )
        for ns in grant.namespaces:
            if not ns or ns != ns.strip() or not ns.strip():
                raise ValueError(
                    f"metadata_grants[{i}]: namespace {ns!r} must be a non-empty, "
                    f"normalized (no surrounding whitespace) name"
                )
            _validate_namespace_entry(i, ns)
        if grant.scopes is not None:
            if not grant.scopes:
                raise ValueError(
                    f"metadata_grants[{i}]: scopes, when present, must list at "
                    f"least one scope (omit the field to cover all scopes)"
                )
            unknown_scopes = [s for s in grant.scopes if s not in METADATA_SCOPES]
            if unknown_scopes:
                raise ValueError(
                    f"metadata_grants[{i}]: unknown scope(s) {unknown_scopes!r}. "
                    f"Valid scopes: {sorted(METADATA_SCOPES)}."
                )


def _validate_namespace_entry(index: int, namespace: str) -> None:
    """Reject a ``*`` that is neither the global wildcard nor a well-formed prefix.

    The shapes refused, and why each matters more than it looks:

    * ``acme.*.news`` — an **interior** wildcard. It reads as a pattern and is not one:
      only a trailing ``.*`` is matched, so this entry would silently match nothing and
      the admin would believe a grant was in place.
    * ``acme*`` — a ``*`` not on a dot boundary. It reads as covering
      ``acme.editorial`` and would not, for the same reason.
    * ``.*`` — a prefix with no root, which is the global wildcard written in a way that
      hides it.
    """
    if namespace == NAMESPACE_WILDCARD:
        return
    if "*" not in namespace:
        return
    if not namespace.endswith(".*"):
        raise ValueError(
            f"metadata_grants[{index}]: namespace {namespace!r} uses '*' somewhere other "
            "than as a trailing '.*'. Only a trailing prefix wildcard is matched, so this "
            "entry would match nothing while reading as a pattern that does."
        )
    if "*" in namespace[: -len(".*")]:
        raise ValueError(
            f"metadata_grants[{index}]: namespace {namespace!r} contains more than one "
            "'*'. Only the trailing '.*' is a wildcard; the others match literally and "
            "so match nothing."
        )
    if not prefix_of(namespace):
        raise ValueError(
            f"metadata_grants[{index}]: namespace {namespace!r} is a prefix with no root. "
            f"Use {NAMESPACE_WILDCARD!r} if a grant over every namespace is intended, so "
            "that it is reviewable as what it is."
        )


def _grant_covers_scope(grant: MetadataGrant, scope: str) -> bool:
    """Return True iff *grant* covers *scope* (absent ``scopes`` = all scopes)."""
    if grant.scopes is None:
        return True
    return scope in grant.scopes


def _grant_matches(grant: MetadataGrant, action: str, namespace: str, scope: str) -> bool:
    """Return True iff *grant* confers *action* on (namespace, scope).

    Three matching forms, checked cheapest first:

    1. the global wildcard ``*``;
    2. an exact name;
    3. a **prefix** entry ``acme.editorial.*``.

    Prefix matching exists for a **behavioural** reason, not a scale one. With only
    all-or-enumerate available, an admin who wants "everything the editorial team
    creates" has two options: enumerate and re-edit the permission set every time a
    namespace is added, or grant ``*``. They grant ``*`` — which silently removes the
    boundary grants exist to draw. Offering the middle ground is what stops the
    workaround.
    """
    if action not in grant.actions:
        return False
    if not _grant_covers_scope(grant, scope):
        return False
    if NAMESPACE_WILDCARD in grant.namespaces:
        return True
    if namespace in grant.namespaces:
        return True
    return any(namespace_under_prefix(namespace, entry) for entry in grant.namespaces)


def grants_allow(
    grants: list[MetadataGrant],
    action: str,
    namespace: str,
    scope: str,
    *,
    grant_tenant_id: str,
    resource_tenant_id: str,
) -> bool:
    """Single pure decision: do these grants allow *action* on (namespace, scope)?

    Deny-by-default: no matching grant → ``False``.

    Fail-closed order (each check can only DENY):

    1. **Strict tenant binding:** if ``grant_tenant_id`` differs
       from ``resource_tenant_id`` the answer is ``False`` — a permission set
       can never authorize a resource in another tenant (cross-tenant deny).
    2. **Collection hard-deny:** ``scope == "collection"`` (any
       dormant scope) is denied regardless of the grants, until the collections
       workstream activates it.
    3. **Unknown vocabulary:** an unknown action or scope is denied.
    4. Otherwise: allowed iff some grant matches the (action, namespace, scope).

    Args:
        grants: The permission set's metadata grants.
        action: The metadata action being attempted (``write``/``promote``/
            ``rollback``).
        namespace: The target namespace name.
        scope: The target scope (``asset``/``entity``/``relationship``/
            ``collection``).
        grant_tenant_id: The tenant of the permission set carrying the grants.
        resource_tenant_id: The tenant of the resource being written.
    """
    # 1. Strict tenant binding — cross-tenant is always denied.
    if grant_tenant_id != resource_tenant_id:
        return False
    # 2. Dormant-scope hard-deny (collection scaffolding).
    if scope in DORMANT_SCOPES:
        return False
    # 3. Fail-closed on unknown vocabulary.
    if action not in METADATA_ACTIONS:
        return False
    if scope not in METADATA_SCOPES:
        return False
    # 4. Deny-by-default: a grant must positively match.
    return any(_grant_matches(g, action, namespace, scope) for g in grants)
