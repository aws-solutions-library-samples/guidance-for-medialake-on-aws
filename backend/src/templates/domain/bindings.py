"""Integration binding resolution — one decision per (node, requirement). Pure Python.

Bindings resolve **per requirement per node**, and that phrasing is the whole
data model. A node declaring two integrations is two decisions; two nodes declaring the
same integration are also two decisions, because the user may legitimately point them
at different accounts. So the identity of a decision is the *pair*, never the ``ref``
alone — and a supplied-bindings map keyed by ``ref`` would silently collapse two nodes
into one and configure a resource against a credential the user chose for a different
node.

The other rule this module exists to hold is that **resolution is computed on read, not
stored on the plan**. The plan is frozen at submission and the supplied bindings
arrive later; folding them into the plan would mean rewriting an immutable record, and
keeping a second "resolved" flag beside it would mean two answers to "is this settled".
So the plan carries the *requirements* and ``run_parameters.bindings`` carries the
*answers*, and this module is the only thing that puts them together.

"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import Field, computed_field

from shared_utilities.models import InternalModel

__all__ = [
    "BINDING_KEY_SEPARATOR",
    "BODY_ID_FIELD",
    "BODY_REF_FIELD",
    "IntegrationCandidate",
    "RequirementResolution",
    "SCOPE_GAP_FIELD",
    "ResolutionSource",
    "auth_family",
    "binding_assignments",
    "binding_key",
    "candidate_from_wire",
    "stamp_scope_gaps",
    "inject_bindings",
    "normalize_supplied",
    "resolve_requirements",
    "split_binding_key",
    "split_logical_node_ref",
    "unresolved_required_refs",
    "unsatisfied_activation_refs",
]

#: Separator inside a supplied-bindings key. Two characters, and not a single colon,
#: because a ``logical_node_ref`` is a dotted node path and a ``ref`` is a free-form
#: label — both of which may contain a colon, and a key that cannot be split back is a
#: key that silently matches the wrong requirement.
BINDING_KEY_SEPARATOR = "::"


def binding_key(logical_node_ref: str, ref: str) -> str:
    """The identity of one binding decision.

    The **pair**, never the ``ref`` alone. Two nodes declaring the same integration
    requirement are two decisions the user is entitled to answer differently, and a
    ``ref``-keyed map would apply the first answer to both.
    """
    return f"{logical_node_ref}{BINDING_KEY_SEPARATOR}{ref}"


def split_binding_key(key: str) -> tuple[str, str]:
    """Inverse of :func:`binding_key`."""
    node, _, ref = str(key).partition(BINDING_KEY_SEPARATOR)
    return node, ref


#: How a node body names the binding it wants. The shipped library writes
#: ``"integration_ref": "slack.primary"`` on the node, matching the manifest's
#: ``integration_bindings[].ref`` — so the *content* declares the join, and the import
#: engine's job is to put the chosen integration id beside it rather than to invent a
#: convention of its own.
BODY_REF_FIELD = "integration_ref"

#: Where the chosen integration id is written on the node.
BODY_ID_FIELD = "integration_id"

#: Prefix a ``logical_node_ref`` uses before the node id. ``pipeline.main:nodes.notify``
#: — the part before the colon is the resource, the part after is a path into its graph.
_NODE_PATH_PREFIX = "nodes."


def split_logical_node_ref(logical_node_ref: str) -> tuple[str, str]:
    """``(resource_logical_id, node_id)`` for a declared requirement.

    A package writes ``{resource_logical_id}:nodes.{node_id}``, because one package's
    requirements span several resources' graphs. A standalone resource has only one
    graph, so it writes the node path alone — and a bare value is therefore read as a
    node in *this* resource rather than as a resource with no node, which is the reading
    that lets both planes share one injector.
    """
    resource, separator, tail = str(logical_node_ref).partition(":")
    if not separator:
        return "", resource.removeprefix(_NODE_PATH_PREFIX)
    return resource, tail.removeprefix(_NODE_PATH_PREFIX)


def binding_assignments(
    rows: Sequence[RequirementResolution], resource_logical_id: str
) -> dict[tuple[str, str], str]:
    """``(node_id, ref) -> integration_id`` for one resource's resolved bindings.

    Scoped to the resource because a package's requirements span several graphs and a
    body only ever contains its own nodes. Keyed by the pair for the same reason the
    answer map is: two nodes in one graph may want the same integration ref and be
    pointed at different accounts.
    """
    assignments: dict[tuple[str, str], str] = {}
    for row in rows:
        if not row.integration_id:
            continue
        owner, node_id = split_logical_node_ref(row.logical_node_ref)
        if owner and owner != resource_logical_id:
            continue
        assignments[(node_id, row.ref)] = row.integration_id
    return assignments


def inject_bindings(
    body: Any, resource_logical_id: str, rows: Sequence[RequirementResolution]
) -> Any:
    """Write the chosen integration ids onto the nodes that asked for them.

    Without this the whole epic is decorative: a user resolves every binding, the import
    proceeds, and the resource lands with ``integration_ref: "slack.primary"`` and no
    account behind it — configured against a binding they *did* supply, which is the
    same broken resource the import refuses to create, arrived at from the other direction.

    The node's own ``integration_ref`` is **left in place**. It is the content's
    declaration of what it needs, it is what a later re-resolution would match on, and
    removing it would make the created resource unable to explain itself.

    Nodes whose ref has no answer are untouched: an optional requirement legitimately
    goes unanswered, and silently writing an empty id would look like a resolved binding
    to whatever reads it next.
    """
    if not isinstance(body, dict):
        return body
    nodes = body.get("nodes")
    if not isinstance(nodes, list):
        return body

    assignments = binding_assignments(rows, resource_logical_id)
    if not assignments:
        return body

    # By ref alone, but only where the ref is unambiguous within this resource — the
    # fallback for content that declares its requirement against the resource rather
    # than against a specific node.
    by_ref: dict[str, str] = {}
    for (_node_id, ref), integration_id in assignments.items():
        by_ref[ref] = "" if ref in by_ref and by_ref[ref] != integration_id else integration_id

    for node in nodes:
        if not isinstance(node, dict):
            continue
        ref = node.get(BODY_REF_FIELD)
        if not isinstance(ref, str) or not ref:
            continue
        node_id = str(node.get("id", ""))
        integration_id = assignments.get((node_id, ref)) or by_ref.get(ref) or ""
        if integration_id:
            node[BODY_ID_FIELD] = integration_id
    return body


class ResolutionSource:
    """Where a requirement's answer came from. Closed — three, and only three."""

    #: The user picked it, or accepted a warned candidate.
    SUPPLIED = "supplied"
    #: Exactly one candidate matched, so nobody was asked.
    AUTO_MATCHED = "auto_matched"
    #: Nothing is chosen. Either the user has not answered, or the match was
    #: ambiguous and *must* be asked rather than guessed.
    UNRESOLVED = "unresolved"


#: OAuth2 auth-method families. The Integrations domain distinguishes the *grant*
#: (``oauth2_client_credentials`` / ``oauth2_authorization_code``) while a template
#: manifest names the *family* (``oauth2``) — because a package author knows their node
#: needs OAuth and has no business knowing which grant a tenant's integration happens to
#: use.
#:
#: Comparing the two spellings directly would match nothing, ever, and it would fail
#: **silently**: every requirement in the catalog would present as un-matchable and the
#: auto-match feature would look like it had simply never found anything. Normalizing to
#: the family still keys on type, which is what auto-matching requires.
_OAUTH2_FAMILY = "oauth2"


def auth_family(value: str) -> str:
    """Reduce an auth method or type to the family a manifest can name."""
    normalized = str(value or "").strip().lower()
    return _OAUTH2_FAMILY if normalized.startswith(_OAUTH2_FAMILY) else normalized


class IntegrationCandidate(InternalModel):
    """One of the tenant's integrations, as a candidate for a requirement.

    ``name`` is carried for display **only**. It plays no part in matching:
    matching on a name would make an import's behaviour depend on what somebody typed
    in a different service, and renaming an integration would silently re-point a
    requirement.
    """

    integration_id: str
    #: The Integrations domain's ``auth_method``, compared by *family* — see
    #: :func:`auth_family`. Named after the field it comes from rather than after the
    #: requirement's ``auth_type``, so the mismatch between the two vocabularies is
    #: visible here instead of being resolved by a hopeful rename.
    auth_method: str
    provider: str
    name: str = ""
    granted_scopes: list[str] = Field(default_factory=list)
    status: str = ""


def candidate_from_wire(row: Mapping[str, Any]) -> IntegrationCandidate | None:
    """Adapt one row of the Integrations list read into a candidate.

    Tolerates both casings because this crosses a service boundary and the response
    envelope camelCases on the way out. Returns ``None`` for a row that cannot be
    matched at all — no id, or no provider — rather than a candidate that would match
    nothing and be offered as a choice.
    """

    def pick(*keys: str) -> Any:
        for key in keys:
            value = row.get(key)
            if value not in (None, ""):
                return value
        return None

    integration_id = pick("integration_id", "integrationId", "id")
    provider = pick("provider")
    if not integration_id or not provider:
        return None

    oauth_config = pick("oauth_config", "oauthConfig") or {}
    scopes = oauth_config.get("scopes") if isinstance(oauth_config, Mapping) else None

    return IntegrationCandidate(
        integration_id=str(integration_id),
        auth_method=str(pick("auth_method", "authMethod") or ""),
        provider=str(provider),
        name=str(pick("display_name", "displayName", "name") or ""),
        granted_scopes=[str(s) for s in (scopes or [])],
        status=str(pick("status") or ""),
    )


class RequirementResolution(InternalModel):
    """One binding decision: what is needed, what answers it, and what is missing.

    Rendered verbatim by the client. Every field a resolution surface needs to
    label a control, warn about a gap, or decide whether to offer a create-inline
    handoff is here, because a client that derived any of them would be a second
    implementation of the auto-matching rules.
    """

    #: The node that needs it. **Always present in the read model**, because the import
    #: requires a parked job to name each unresolved requirement *against its node* —
    #: "Slack" is not an actionable answer when four nodes want Slack.
    logical_node_ref: str
    node_type: str
    ref: str
    provider: str
    auth_type: str
    required: bool
    required_scopes: list[str] = Field(default_factory=list)

    #: The chosen integration, if any.
    integration_id: str | None = None
    source: str = ResolutionSource.UNRESOLVED
    #: Candidates the user may pick from. Empty when exactly one matched (nothing to
    #: decide) or when none did (the create-inline case).
    candidates: list[IntegrationCandidate] = Field(default_factory=list)
    #: Scopes the requirement needs that the chosen integration does not grant. A
    #: **warning, not a refusal**: the user may proceed knowingly.
    scope_gap: list[str] = Field(default_factory=list)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def resolved(self) -> bool:
        return self.integration_id is not None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_decision(self) -> bool:
        """Whether a human still has to answer this one.

        An **optional** requirement left unanswered does not need a decision — it is a
        capability the resource can run without. Only a required one parks the job.
        """
        return self.required and not self.resolved

    @computed_field  # type: ignore[prop-decorator]
    @property
    def satisfies_activation(self) -> bool:
        """Whether this binding is good enough to activate the resource it belongs to.

        A resolved-but-under-scoped binding is deliberately **not** enough. It
        lets the import proceed and the resource be created, and then the resource lands
        ``created_inactive`` with the gap named — which is the honest outcome, because
        activating against a credential that cannot do the work would produce a resource
        that looks live and fails on first use.
        """
        return self.resolved and not self.scope_gap

    def to_api_response(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_none=True)


def normalize_supplied(supplied: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """Coerce the stored bindings map into ``key -> {integration_id, ...}``.

    Two shapes are accepted because two are legitimately written: the API stores an
    object per decision, and a caller may reasonably send the bare integration id. A
    bare string is the same answer with less ceremony, and refusing it would be a
    contract detail with no product meaning.
    """
    out: dict[str, dict[str, Any]] = {}
    for key, value in (supplied or {}).items():
        if isinstance(value, str):
            out[str(key)] = {"integration_id": value}
        elif isinstance(value, Mapping):
            answer = dict(value)
            # Both spellings, because this map's *values* are pass-through JSON. The
            # request model declares `bindings` as a free-form dict so the keys survive
            # verbatim (they carry a node ref), and the same pass-through means the
            # nested object is **not** case-mapped on the way in. Reading only
            # `integration_id` here would drop every answer a camelCase client sent —
            # silently, as an unresolved requirement.
            if "integration_id" not in answer and "integrationId" in answer:
                answer["integration_id"] = answer["integrationId"]
            out[str(key)] = answer
    return out


def resolve_requirements(
    plan_bindings: Sequence[Mapping[str, Any]],
    supplied: Mapping[str, Any] | None = None,
    candidates: Sequence[IntegrationCandidate] | None = None,
) -> tuple[RequirementResolution, ...]:
    """Fold the plan's requirements together with whatever answers exist.

    Order is the plan's order, which is the resolved resources' declaration order — so
    the resolution surface lists requirements in the same sequence the entry detail
    showed them, rather than in whatever order a dict happened to iterate.

    ``candidates`` is the tenant's integration list. Passing ``None`` means "nobody has
    looked", which is materially different from "nothing matched": the first leaves the
    requirement unresolved with no candidates to offer, the second leaves it unresolved
    *and* tells the surface to offer a create-inline handoff. The caller supplies the
    list; before it, every requirement is honestly unanswered.
    """
    answers = normalize_supplied(supplied)
    rows: list[RequirementResolution] = []

    for declared in plan_bindings or ():
        logical_node_ref = str(declared.get("logical_node_ref", ""))
        ref = str(declared.get("ref", ""))
        required_scopes = [str(s) for s in declared.get("required_scopes") or []]
        row = RequirementResolution(
            logical_node_ref=logical_node_ref,
            node_type=str(declared.get("node_type", "")),
            ref=ref,
            provider=str(declared.get("provider", "")),
            auth_type=str(declared.get("auth_type", "")),
            required=bool(declared.get("required", True)),
            required_scopes=required_scopes,
        )

        answer = answers.get(binding_key(logical_node_ref, ref))
        matched = _match(row, candidates) if answer is None else None

        if answer is not None and answer.get("integration_id"):
            chosen = _candidate_for(str(answer["integration_id"]), candidates)
            row = row.model_copy(
                update={
                    "integration_id": str(answer["integration_id"]),
                    "source": ResolutionSource.SUPPLIED,
                    # A **recorded** gap wins over a computed one. The gap is frozen when
                    # the user accepts the warning, because the activation decision happens
                    # minutes later in a task that does not read the tenant's integrations
                    # — and must not, or a scope granted elsewhere in the meantime would
                    # silently activate a resource the user was told would be inactive.
                    "scope_gap": _recorded_gap(answer)
                    if _has_recorded_gap(answer)
                    else _scope_gap(required_scopes, chosen),
                }
            )
        elif matched is not None and len(matched) == 1:
            # Exactly one candidate: applied without asking.
            row = row.model_copy(
                update={
                    "integration_id": matched[0].integration_id,
                    "source": ResolutionSource.AUTO_MATCHED,
                    "scope_gap": _scope_gap(required_scopes, matched[0]),
                }
            )
        elif matched is not None:
            # Zero or more than one: presented for a decision rather than guessed.
            row = row.model_copy(update={"candidates": list(matched)})

        rows.append(row)

    return tuple(rows)


def _match(
    requirement: RequirementResolution, candidates: Sequence[IntegrationCandidate] | None
) -> tuple[IntegrationCandidate, ...] | None:
    """Candidates for one requirement, or ``None`` if nobody has looked.

    **Keys on type and provider only**. Name plays no part: matching on it
    would make an import's behaviour depend on what somebody typed in a different
    service, and renaming an integration would silently re-point a requirement.

    Scope sufficiency is **not** part of the match. An under-scoped integration is
    still a candidate — it is selectable with a warning, and excluding it here would
    turn a warning into a dead end for a user who has exactly one integration.
    """
    if candidates is None:
        return None
    wanted = auth_family(requirement.auth_type)
    return tuple(
        candidate
        for candidate in candidates
        if auth_family(candidate.auth_method) == wanted
        and candidate.provider == requirement.provider
    )


def _candidate_for(
    integration_id: str, candidates: Sequence[IntegrationCandidate] | None
) -> IntegrationCandidate | None:
    for candidate in candidates or ():
        if candidate.integration_id == integration_id:
            return candidate
    return None


#: Key under which an accepted scope shortfall is frozen onto the answer.
SCOPE_GAP_FIELD = "scope_gap"


def _has_recorded_gap(answer: Mapping[str, Any]) -> bool:
    """Whether this answer carries a frozen gap — including a frozen *empty* one.

    Presence matters, not truthiness: an answer recorded with ``scope_gap: []`` is a
    positive statement that the chosen integration was sufficient when it was chosen.
    Falling back to recomputation there would re-open a question that was already settled,
    and with no candidate list to settle it against the answer would come back "unknown".
    """
    return SCOPE_GAP_FIELD in answer or "scopeGap" in answer


def _recorded_gap(answer: Mapping[str, Any]) -> list[str]:
    raw = answer.get(SCOPE_GAP_FIELD)
    if raw is None:
        raw = answer.get("scopeGap")
    return [str(scope) for scope in (raw or [])]


def stamp_scope_gaps(
    plan_bindings: Sequence[Mapping[str, Any]],
    supplied: Mapping[str, Any] | None,
    candidates: Sequence[IntegrationCandidate] | None,
) -> dict[str, dict[str, Any]]:
    """Freeze each answer together with the shortfall the user accepted with it.

    Called at the two points where an answer becomes durable — submission and resume —
    because those are the only moments the tenant's integrations have been read. What is
    stored is the decision *as it was presented*: this integration, and these scopes it
    could not cover.

    Answers with no candidate list to check against are stored **without** a gap field
    rather than with an empty one, so "we could not check" stays distinguishable from
    "we checked and it was fine".
    """
    answers = normalize_supplied(supplied)
    if candidates is None:
        return answers

    resolved = {
        binding_key(row.logical_node_ref, row.ref): row
        for row in resolve_requirements(plan_bindings, supplied, candidates)
    }
    stamped: dict[str, dict[str, Any]] = {}
    for key, answer in answers.items():
        row = resolved.get(key)
        if row is None or not row.integration_id:
            stamped[key] = answer
            continue
        stamped[key] = {**answer, SCOPE_GAP_FIELD: list(row.scope_gap)}
    return stamped


def _scope_gap(required_scopes: Sequence[str], chosen: IntegrationCandidate | None) -> list[str]:
    """Required scopes the chosen integration does not grant.

    An **unknown** integration yields no gap rather than a total gap: we have not
    looked, and reporting every scope as missing would make an un-enumerated
    integration list read as a broken credential.
    """
    if chosen is None or not required_scopes:
        return []
    granted = set(chosen.granted_scopes or ())
    return [scope for scope in required_scopes if scope not in granted]


def unresolved_required_refs(rows: Sequence[RequirementResolution]) -> tuple[str, ...]:
    """Keys of the requirements that still park the job.

    Returns **binding keys**, not bare refs, so a message naming what is missing names
    the node too — "two nodes need Slack and you have answered one" is only sayable if
    the two are distinguishable.
    """
    return tuple(binding_key(row.logical_node_ref, row.ref) for row in rows if row.needs_decision)


def unsatisfied_activation_refs(rows: Sequence[RequirementResolution]) -> tuple[str, ...]:
    """Keys of resolved requirements whose scopes fall short.

    Separate from :func:`unresolved_required_refs` because they have opposite effects:
    an unresolved requirement **parks** the job, while an under-scoped one lets it run
    and makes the resource land ``created_inactive``. Collapsing them would either
    block an import the user knowingly accepted, or activate against a credential that
    cannot do the work.
    """
    return tuple(
        binding_key(row.logical_node_ref, row.ref) for row in rows if row.resolved and row.scope_gap
    )
