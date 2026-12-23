"""Publish-time conformance validation — pure Python, no AWS imports.

Validates a parsed source manifest before it is compiled into an immutable
release. Each failure raises a ``TEMPLATE-NNN`` domain error:

* duplicate ``resource_logical_id`` within a package → ``TEMPLATE-005``
* dependency target not a declared resource → ``TEMPLATE-004``
* circular dependency (via :mod:`domain.dependency_graph`) → ``TEMPLATE-006``
* referenced standalone resource missing from the catalog → ``TEMPLATE-008``
* snapshot/resource kind mismatch → ``TEMPLATE-009``
* invalid integration binding declaration → ``TEMPLATE-015``
* malformed manifest (bad SemVer, missing body, ...) → ``TEMPLATE-004``

"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from typing import Any

from domain.dependency_graph import Edge, topological_order
from domain.errors import (
    DuplicateLogicalIdError,
    InvalidBindingDeclarationError,
    InvalidManifestError,
    MissingReferencedResourceError,
    SnapshotKindMismatchError,
)
from domain.import_plan import MAX_RESOURCES_PER_PACKAGE, VARIANTS_BY_KIND
from domain.manifests import (
    NodeRequirementDecl,
    ResourceKind,
    StandaloneResourceSource,
    TemplatePackageSource,
    VariableDecl,
    normalize_variable_decls,
)
from domain.semver import Version
from domain.substitution import find_placeholders

__all__ = [
    "DESTINATION_TEMPLATE_PATTERN",
    "STARTER_SKILL_SCOPE_CEILING",
    "VARIABLE_NAME_PATTERN",
    "assert_kind_matches",
    "body_variable_references",
    "validate_binding_declarations",
    "validate_body_variable_references",
    "validate_display_name_variables_are_scoped",
    "validate_hydration_declaration",
    "validate_package_manifest",
    "validate_skill_scope_ceiling",
    "validate_standalone_manifest",
    "validate_variable_declarations",
    "validate_variant_declaration",
]

#: The platform-declared provisioning ceiling for shipped skills.
#:
#: A starter skill is enabled the moment it lands — the single documented
#: exception to imported skills arriving disabled — so the scopes it carries are
#: exercised with nobody having reviewed them in the tenant. This set bounds what
#: an auto-enabled skill may ask for: read-and-invoke surfaces only, never a
#: write or an admin scope.
#:
#: The Agents service enforces the same ceiling at registration
#: (``agents/domain/skill_provisioning.py``) — it owns enablement, and a
#: publish-time check cannot bind a service it does not own. The two constants
#: cannot import each other (separate Lambda packages), so this is a deliberate
#: duplication held together by a parity test.
STARTER_SKILL_SCOPE_CEILING = frozenset(
    {
        "assets:read",
        "assets:search",
        "collections:read",
        "pipelines:read",
        "prompts:read",
        # ``use_prompt``: compile for Apply, record the execution.
        "prompts:execute",
        "models:invoke",
    }
)


def validate_skill_scope_ceiling(body: Any, *, ref: str) -> None:
    """Refuse a shipped skill whose scopes exceed the provisioning ceiling.

    Publish-time and per-skill, which is what makes the pack's refusal
    **all-or-nothing rather than partially applied**: a skill that fails here never
    publishes, so the pack referencing it cannot resolve (TEMPLATE-008) and nothing
    from the pack reaches any tenant. There is no state in which three of four
    skills landed.
    """
    if not isinstance(body, Mapping):
        raise InvalidManifestError(
            f"{ref}: a skill body must be a JSON object (the registration payload)",
            field="body",
        )
    scopes = body.get("requiredScopes", body.get("required_scopes", [])) or []
    excess = sorted(set(map(str, scopes)) - STARTER_SKILL_SCOPE_CEILING)
    if excess:
        raise InvalidManifestError(
            f"{ref} declares scopes above the provisioning ceiling: "
            + ", ".join(excess)
            + " — an auto-enabled skill may carry only "
            + ", ".join(sorted(STARTER_SKILL_SCOPE_CEILING))
        )


def validate_package_manifest(
    manifest: TemplatePackageSource,
    available_resources: Mapping[str, AbstractSet[str]] | None = None,
) -> None:
    """Validate a package source manifest for publish.

    Args:
        manifest: The parsed package source manifest.
        available_resources: Optional map of ``standalone_resource_id`` -> the set
            of published versions. When provided, each referenced resource must
            exist (else ``TEMPLATE-008``).
    """
    resources = manifest.spec.resources

    # 0. Size ceiling (TEMPLATE-004). Enforced here — the point before which
    #    nothing has been created and a refusal is free — as well as at plan time,
    #    which only exists to catch content published before this gate did.
    if len(resources) > MAX_RESOURCES_PER_PACKAGE:
        raise InvalidManifestError(
            f"package {manifest.metadata.package_id!r} declares {len(resources)} resources, "
            f"above the ceiling of {MAX_RESOURCES_PER_PACKAGE}"
        )

    # 1. Unique resource_logical_id within the package (TEMPLATE-005).
    seen: set[str] = set()
    for resource in resources:
        if resource.logical_id in seen:
            raise DuplicateLogicalIdError(f"duplicate resource_logical_id: {resource.logical_id!r}")
        seen.add(resource.logical_id)

    # 2. Dependency targets must reference declared logical ids (TEMPLATE-004).
    for resource in resources:
        for dep in resource.dependencies:
            if dep.target not in seen:
                raise InvalidManifestError(
                    f"dependency target {dep.target!r} on {resource.logical_id!r} "
                    "is not a declared resource"
                )

    # 3. Dependency graph must be acyclic (TEMPLATE-006, raised by topological_order).
    edges = [
        Edge(resource.logical_id, dep.target, dep.type)
        for resource in resources
        for dep in resource.dependencies
    ]
    topological_order([r.logical_id for r in resources], edges)

    # 4. Referenced standalone resources must exist when a catalog is provided
    #    (TEMPLATE-008).
    if available_resources is not None:
        for resource in resources:
            if resource.resource_ref not in available_resources:
                raise MissingReferencedResourceError(
                    f"referenced standalone resource {resource.resource_ref!r} "
                    f"(logical id {resource.logical_id!r}) is not in the catalog"
                )

    # Binding declaration validity is deliberately NOT here: the publish gate
    # order places it after SemVer resolution and kind consistency, both
    # of which need the catalog, so the publisher sequences it. Call
    # :func:`validate_binding_declarations` directly when validating in isolation.


def validate_standalone_manifest(manifest: StandaloneResourceSource) -> None:
    """Validate a standalone-resource source manifest for publish (TEMPLATE-004)."""
    # declared_version must be a strict SemVer (raises InvalidManifestError).
    Version.parse(manifest.spec.declared_version)
    body = manifest.spec.body
    if not body.content_type or not body.path:
        raise InvalidManifestError(
            f"standalone resource {manifest.metadata.standalone_resource_id!r} "
            "body requires content_type and path"
        )
    validate_variable_declarations(manifest.spec.variables)
    # Binding declarations must be well-formed here too (TEMPLATE-015): the
    # standalone plane gained node requirements and its publish path
    # never validated them — a malformed binding then surfaced at *import*, to a
    # user who cannot fix the manifest.
    validate_binding_declarations(manifest.spec.node_requirements)
    validate_variant_declaration(
        kind=str(manifest.metadata.kind),
        variant=manifest.metadata.variant,
        ref=f"standalone resource {manifest.metadata.standalone_resource_id!r}",
    )


def validate_variant_declaration(*, kind: str, variant: str | None, ref: str) -> None:
    """A kind with several create routes must say which one it targets (TEMPLATE-004).

    **Required at publish, not defaulted at import.** The single hardcoded schema
    route this replaces accepted every schema type and silently filed all of them as
    ``asset/segment`` — a 201, then a permanent 404 at the route the author meant.
    Defaulting here would reproduce that, one layer up: the author is present at
    publish and is the only person who knows what the schema is.

    Releases published *before* the field existed are a separate case and are not
    refused — ``resolve_variant`` maps them to the one route they can have been
    created as. That leniency is deliberately confined to the plan path, where the
    author is already gone.
    """
    allowed = VARIANTS_BY_KIND.get(str(kind))
    declared = (variant or "").strip()

    if allowed is None:
        if declared:
            raise InvalidManifestError(
                f"{ref} declares variant {declared!r}, but {kind!r} resources have a "
                "single create route and take no variant",
                field="variant",
            )
        return

    if not declared:
        raise InvalidManifestError(
            f"{ref} is a {kind!r} resource and must declare which sub-collection it "
            f"targets via metadata.variant — one of {sorted(allowed)}. Its create "
            "route is the only thing that records the type, so an undeclared "
            "resource would be filed under whatever the default happened to be.",
            field="variant",
        )

    if declared not in allowed:
        raise InvalidManifestError(
            f"{ref} declares unknown variant {declared!r}; "
            f"{kind!r} resources accept one of {sorted(allowed)}",
            field="variant",
        )


def validate_hydration_declaration(
    *,
    hydration: Any,
    node_requirements: Iterable[NodeRequirementDecl],
    variables: Any,
    ref: str,
    model_requirements: Iterable[Any] = (),
) -> None:
    """Content marked for auto-hydration must be importable with nobody present.

    Hydration runs at deploy. An import that parks waits for a person, and at deploy
    there isn't one — the deploy hangs on its poll timeout and fails, hours or weeks
    after the manifest defect that caused it was written. There are exactly two ways
    an import parks, so there are exactly two clauses here:

    * **No integration bindings.** A binding is a per-tenant credential decision;
      no default can answer it.
    * **No effectively-required variables.** ``effective_required`` is the
      rule — required if declared required *or* if it has no default — so a
      variable that would park the import cannot hide behind ``required: false``.

    A third clause is about time, not people: **no self-hosted models.** Installing a
    model takes minutes and the deploy polls each hydrated entry for a few, so content
    that needs one cannot promise to finish inside the deploy.

    Publish-time (TEMPLATE-004), because publish is the last moment the author is
    present and the first moment the promise "this deploys unattended" can be made.
    """
    if not hydration or not getattr(hydration, "auto", False):
        return
    models = sorted({str(getattr(m, "model_id", "")) for m in model_requirements or ()})
    if models:
        raise InvalidManifestError(
            f"{ref} is marked for auto-hydration but needs self-hosted models "
            + ", ".join(models)
            + " — installing a model takes longer than deploy-time hydration waits"
        )
    requirements = list(node_requirements or ())
    if requirements:
        refs = sorted(req.logical_node_ref for req in requirements)
        raise InvalidManifestError(
            f"{ref} is marked for auto-hydration but declares integration bindings on "
            + ", ".join(refs)
            + " — a binding parks the import, and deploy-time hydration has nobody to resume it"
        )
    from domain.manifests import effective_required, normalize_variable_decls

    undefaulted = sorted(
        decl.name for decl in normalize_variable_decls(variables) if effective_required(decl)
    )
    if undefaulted:
        raise InvalidManifestError(
            f"{ref} is marked for auto-hydration but declares variables with no default: "
            + ", ".join(undefaulted)
            + " — an unsupplied required variable parks the import during deploy"
        )


#: Declared variable names are constrained so the wire form and the storage form are
#: byte-identical. The platform's camelCase mapper is not injective over
#: user-authored keys — ``slack_channel_id_2 → slackChannelId2 → slack_channel_id2``
#: does not round-trip — so a name outside this grammar could reach a destination
#: renamed. The grammar is enforced at publish, which is the only point where
#: refusing costs nothing.
VARIABLE_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

#: Substituting a credential is not a supported use of a variable: values are
#: persisted verbatim in a job's ``run_parameters`` and shown on the job record for
#: audit, so a variable *designed* to hold a secret makes the audit trail a secret
#: store. The bindings path is the only credential path.
#:
#: Matched as the **whole name or its suffix at an underscore boundary**, not as a
#: substring. Substring matching rejected `token_bucket_size`, which is a queue
#: setting — and a lint that refuses correct manifests gets disabled rather than
#: obeyed. The trade is an accepted false negative (`secret_sauce` passes); a
#: name-based heuristic cannot have neither, and a false negative is caught downstream
#: by the value-level secret scan at submission, whereas a false positive is not
#: caught by anything.
#: Single generic words. Matched only as the **whole name or its suffix** at an
#: underscore boundary, because as a prefix they are usually a modifier of something
#: innocent — `token_bucket_size` is a queue setting, `keyframe_interval` is a codec
#: setting.
_CREDENTIAL_WORDS = frozenset(
    {"password", "passwd", "secret", "token", "key", "apikey", "credential", "credentials"}
)

#: Two-word credential terms. Matched **anywhere** in the name: a compound like
#: `private_key` appearing at all is a far stronger signal than a bare `key`, so
#: `private_key_pem` is caught even though the term is a prefix there.
_CREDENTIAL_TERMS = (
    "api_key",
    "secret_key",
    "access_key",
    "private_key",
    "public_key",
    "auth_token",
    "access_token",
    "refresh_token",
    "bearer_token",
    "client_secret",
    "shared_secret",
)


def _is_credential_shaped(name: str) -> bool:
    """Whether ``name`` names a credential (variables are never secrets).

    Two rules, because one rule cannot serve both signal strengths:

    * a **compound** credential term anywhere in the name, and
    * a **single** credential word as the whole name or its trailing segment.

    Deliberately not a substring match on single words: that rejected
    `token_bucket_size`, and a lint that refuses correct manifests gets disabled
    rather than obeyed. The residual false negative (`secret_sauce`) is caught
    downstream by the value-level secret scan at submission; a false positive is
    caught by nothing.
    """
    lowered = name.lower()
    if any(term in lowered for term in _CREDENTIAL_TERMS):
        return True
    if lowered in _CREDENTIAL_WORDS:
        return True
    parts = lowered.split("_")
    # Progressively longer suffixes, so `slack_token` matches on `token`.
    return any("_".join(parts[index:]) in _CREDENTIAL_WORDS for index in range(1, len(parts)))


def validate_variable_declarations(variables: Iterable[VariableDecl]) -> None:
    """Reject malformed, duplicate or credential-shaped variable declarations.

    Raises ``TEMPLATE-004`` — a nonconformant manifest, refused at publish rather
    than discovered at import, when the only remedy is to republish.
    """
    seen: set[str] = set()
    for decl in variables:
        name = decl.name
        if not VARIABLE_NAME_PATTERN.match(name or ""):
            raise InvalidManifestError(
                f"variable name {name!r} must match {VARIABLE_NAME_PATTERN.pattern} so the "
                "wire and storage forms are byte-identical",
                field="variables",
            )
        if name in seen:
            raise InvalidManifestError(
                f"variable {name!r} is declared more than once", field="variables"
            )
        seen.add(name)

        if _is_credential_shaped(name):
            raise InvalidManifestError(
                f"variable {name!r} is credential-shaped; variables are never secrets "
                "(they are persisted on the job record for audit). Declare an "
                "integration binding instead.",
                field="variables",
            )


#: A reference in the **destination's own** templating syntax. The Prompts Service,
#: the Agents Service and pipeline node configuration all parameterize at *their*
#: runtime with ``{{name}}``, and Templates must **not** substitute those — doing so
#: would bake a value into a prompt that was designed to take one per execution.
#: They are still *references*, though, which is the whole point: a lint that only
#: counted ``${...}`` would report `max_words` as dead in a prompt that plainly uses
#: it, and the fix a publisher would then make is to delete a working variable.
DESTINATION_TEMPLATE_PATTERN = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")


def body_variable_references(body: Any) -> set[str]:
    """Every variable name a body references, in **either** templating syntax."""
    references = set(find_placeholders(body))
    if isinstance(body, str):
        references.update(DESTINATION_TEMPLATE_PATTERN.findall(body))
    else:
        import json as _json

        try:
            serialized = _json.dumps(body)
        except (TypeError, ValueError):
            serialized = str(body)
        references.update(DESTINATION_TEMPLATE_PATTERN.findall(serialized))
    return references


def validate_body_variable_references(
    body: Any,
    variables: Iterable[VariableDecl],
    *,
    ref: str = "",
) -> None:
    """Both directions of the body↔declaration relationship must hold.

    * A body referencing an **undeclared** variable can never be substituted, so the
      resource is unimportable — and it would only be discovered by a user watching
      an import fail. Checked against ``${...}`` only: a ``{{...}}`` token belongs to
      the destination's own templating and is the destination's to validate.
    * A body-targeted declaration **referenced nowhere** is asked for at import time
      and then silently discarded, which is worse than useless: it teaches the user
      that the value they supplied did something.
    * A body-targeted declaration referenced **only** as ``{{name}}`` is the same defect
      wearing a disguise, and it is the one this lint used to let through. Templates
      substitutes ``${...}`` and nothing else, so such a variable is collected on the
      import form, stored on the job for audit, and then dropped — the destination fills
      the token from its own runtime, ignoring whatever was supplied. Two shapes of it
      shipped: ``sports-review-agent`` 1.0.0 wrote ``{{model_id}}`` where every later
      version writes ``${model_id}`` (a plain typo, silent for three releases), and
      ``review-system-prompt`` declared ``max_words`` as a template variable when it is a
      Prompts Service *slot* with its own default — its own description said the value
      was "not substituted at import", which is precisely the admission that the
      declaration did nothing.

    Both are publish-time refusals (``TEMPLATE-004``) because publish is the last
    point at which the author is still present.

    The unused checks apply **only to body-targeted variables**. A variable declaring
    ``substitute_into: display_name`` leaves no body reference by construction (the
    second substitution surface), so demanding one would reject every shipped pipeline
    for being correct.
    """
    declared = {decl.name for decl in variables}
    body_targeted = {decl.name for decl in variables if decl.substitute_into == "body"}

    # Split deliberately: `${...}` is what Templates substitutes, `{{...}}` is what the
    # destination fills. A declaration needs the FORMER to do anything at all, and the
    # difference between "you referenced nothing" and "you referenced the wrong syntax"
    # is the difference between two remedies.
    substitutable = set(find_placeholders(body))
    destination_only = body_variable_references(body) - substitutable

    # The undeclared check applies to ``${...}`` placeholders ONLY — the syntax
    # Templates itself substitutes. A ``{{...}}`` token is the DESTINATION's own,
    # and the destination owns validating it: a Prompts slot the pipeline node fills
    # at runtime (``{{image_url}}``, written by analyze-image's ``imageSlot``) has no
    # business being declared as a template variable, because no user ever supplies
    # it — demanding a declaration would put it on the import form and ask a person
    # for a value the engine fills.
    undeclared = sorted(substitutable - declared)
    if undeclared:
        raise InvalidManifestError(
            f"{ref or 'body'} references undeclared variables: "
            + ", ".join(f"${{{name}}}" for name in undeclared),
            field="body",
        )

    inert = sorted(body_targeted & destination_only)
    if inert:
        raise InvalidManifestError(
            f"{ref or 'manifest'} declares body variables that only the destination can "
            "fill: "
            + ", ".join(f"{name} (referenced as {{{{{name}}}}})" for name in inert)
            + ". Templates substitutes ${...} and nothing else, so a value supplied for "
            "these would be collected and discarded. Reference them as ${name} if the "
            "import should set them, or remove the declaration if the destination fills "
            "them at its own runtime.",
            field="variables",
        )

    unused = sorted(body_targeted - substitutable - destination_only)
    if unused:
        raise InvalidManifestError(
            f"{ref or 'manifest'} declares body variables that nothing references: "
            + ", ".join(unused)
            + ". Reference them, remove them, or declare substitute_into: display_name.",
            field="variables",
        )


def validate_display_name_variables_are_scoped(
    variables_by_logical_id: Mapping[str, Any],
    *,
    ref: str = "",
) -> None:
    """Two resources in one package may not share a display-name variable.

    Variables are **package-scoped** at import: the surface is the union over the
    package's resources, so one name takes one value. A display-name variable decides
    what a resource is CALLED, so two resources declaring ``pipeline_name`` both receive
    the same string and the second create fails on a duplicate name — after the first has
    already been made. The blast radius is a half-imported package, which is why this is a
    publish-time refusal and not a runtime one.

    Found live on ``marengo-embeddings-suite``: three pipelines each declared
    ``pipeline_name``, one was created under another's default, and the rest died on
    ``PIPE_003``. The fix was to rename them ``{modality}_pipeline_name`` — a convention,
    held by nothing, which is what this replaces.

    Body-targeted variables are deliberately NOT checked: sharing one is the normal way a
    package asks a question once and substitutes the answer into several resources (a
    bucket name, a model id), and refusing it would break the feature.

    Args:
        variables_by_logical_id: Resource logical id → that resource's declarations, in
            either manifest shape.
        ref: What to name in the message.

    Raises:
        InvalidManifestError: (``TEMPLATE-004``) on any shared display-name variable, with
            every collision reported at once.
    """
    declared_by: dict[str, list[str]] = {}
    for logical_id, declared in variables_by_logical_id.items():
        for decl in normalize_variable_decls(declared):
            if decl.substitute_into == "display_name":
                declared_by.setdefault(decl.name, []).append(logical_id)

    collisions = {
        name: sorted(owners) for name, owners in declared_by.items() if len(set(owners)) > 1
    }
    if collisions:
        raise InvalidManifestError(
            f"{ref or 'package'} has resources sharing a display-name variable: "
            + "; ".join(
                f"{name!r} is declared by {', '.join(repr(o) for o in owners)}"
                for name, owners in sorted(collisions.items())
            )
            + ". Variables are package-scoped, so one value would name several resources "
            "and every create after the first would fail on a duplicate name. Give each "
            "resource its own variable (e.g. a per-modality prefix).",
            field="variables",
        )


def validate_binding_declarations(node_requirements: Iterable[NodeRequirementDecl]) -> None:
    """Each integration binding needs ref/provider/auth_type; refs unique per node."""
    for requirement in node_requirements:
        seen_refs: set[str] = set()
        for binding in requirement.integration_bindings:
            if not binding.ref or not binding.provider or not binding.auth_type:
                raise InvalidBindingDeclarationError(
                    f"binding on node {requirement.logical_node_ref!r} requires "
                    "ref, provider, and auth_type"
                )
            if binding.ref in seen_refs:
                raise InvalidBindingDeclarationError(
                    f"duplicate binding ref {binding.ref!r} on node "
                    f"{requirement.logical_node_ref!r}"
                )
            seen_refs.add(binding.ref)


def assert_kind_matches(
    expected: ResourceKind,
    actual: ResourceKind,
    *,
    ref: str,
) -> None:
    """Raise ``TEMPLATE-009`` when a resource's declared kind != its snapshot kind."""
    if expected != actual:
        raise SnapshotKindMismatchError(
            f"resource {ref!r} declared kind {expected.value!r} "
            f"but snapshot kind is {actual.value!r}"
        )
