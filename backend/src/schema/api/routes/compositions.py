"""The composition and impact routes (final resource family).

Three operations: ``POST /v1/schemas/compositions/resolve``,
``POST /v1/schemas/compositions/validate`` and
``GET /v1/schemas/blocks/{blockId}/dependents``.

**This module is what makes deleting ``resolve_validate.py`` possible, and it had to land in
the same change.** That module's ``_validate_against_schema`` is a hand-rolled walk over a
schema document, and on an artifact it **fails open**: the artifact is ``$defs`` + ``$ref``,
so a walk that does not follow references never reaches the fields a ``$ref`` introduces and
reports an instance clean because it never looked. Removing it *before* a real validator
existed would have taken away retired-model validation without providing the current model's; adding a real validator
while leaving it reachable would have left two validators disagreeing, with the fail-open one
answering for every path. Either order alone is worse than doing both at once.

``validate_instance`` uses ``jsonschema``'s ``Draft202012Validator``, so ``$ref``, ``$defs``
and ``unevaluatedProperties`` are honoured by a real implementation rather than approximated —
which is the whole reason a library was chosen over a walk, and the reason
spiked whether ``"_block": {"const": …}`` survives mount-site closure in the validator the
consumer side actually runs.

**Composition is a semilattice join**, so ``["video","news"]`` and ``["news","video"]`` produce
a **byte-identical** artifact and where two profiles tighten the same mount the result is the
*meet* of their constraints. That property is why ``resolve`` can be cached per profile-set
combination rather than per instance.

**Validation precedes compilation, deliberately.** A non-composing profile set is refused with
a taxonomy code naming both sources and the contested path (``SCHEMA-052``…``SCHEMA-056``,
``SCHEMA-058``), because the alternative is a JSON Schema compile failure — technically
accurate and useless to the author who has to fix it.

"""

from __future__ import annotations

import os
from typing import Any

from app import app
from aws_lambda_powertools import Logger
from domain.block_compiler import compile_composition
from domain.conflicts import validate_profile_set
from domain.dependents import mounts_pinning
from domain.errors import SchemaNotFoundError, SchemaValidationError
from domain.instance_validator import group_failures_by_block, validate_instance
from domain.mount_table import compilation_cache_key, effective_mount_table
from domain.origin_fence import partition_by_origin
from domain.records import Axis, Block, BlockVersion, SchemaProfile
from domain.vocabulary import Origin
from infra.constants import TABLE_NAME_ENV_VAR
from infra.record_repository import RecordRepository
from preconditions import compute_etag
from pydantic import ConfigDict

from shared_utilities import get_current_context
from shared_utilities.api_helpers import json_response, parse_request_body
from shared_utilities.models import BaseRequest

logger = Logger(child=True)

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))

#: A resolve of more profiles than this is refused rather than attempted.
#:
#: Not a performance guard. A profile SET is a semilattice join, so every added profile can only
#: narrow — and a set this large almost certainly means a caller passed a list of *candidates*
#: rather than the set an instance actually resolved to. Compiling it would produce a valid
#: artifact describing nothing any asset has.
_MAX_PROFILE_SET = 24


class ResolveRequest(BaseRequest):
    """``POST /compositions/resolve`` body.

    Order is irrelevant by construction — composition is a semilattice join — so the request
    deliberately does not offer a way to express precedence. A caller who believed order
    mattered would be encoding an assumption the compiler does not honour.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    profile_ids: list[str]


class ValidateRequest(BaseRequest):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    profile_ids: list[str]
    instance: dict[str, Any]


def _load_profile_set(
    tenant_id: str, profile_ids: list[str]
) -> tuple[list[SchemaProfile], dict[str, Block], dict[str, BlockVersion], dict[str, Axis]]:
    """Resolve a profile set to the records the compiler needs.

    Every lookup is checked. A missing profile, block or major is refused rather than skipped:
    silently compiling the subset that resolved produces a **valid artifact for a smaller
    composition than the caller asked for**, and the caller has no way to tell — which is the
    same failure shape as the fail-open walk this module replaces, arrived at from the other
    direction.
    """
    if not profile_ids:
        raise SchemaValidationError(
            "profileIds must name at least one profile. An empty set compiles to an artifact "
            "that validates every document.",
            field="profileIds",
        )
    if len(profile_ids) > _MAX_PROFILE_SET:
        raise SchemaValidationError(
            f"{len(profile_ids)} profiles is beyond the {_MAX_PROFILE_SET}-profile ceiling. A "
            "set this large is almost always a list of candidates rather than the set an "
            "instance resolved to, and compiling it yields an artifact describing nothing.",
            field="profileIds",
        )

    # Deduplicated because the join is idempotent — the same profile twice changes nothing —
    # but the ORDER of first appearance is kept so a diagnostic reads back in the caller's
    # terms rather than sorted.
    seen: dict[str, None] = {}
    for profile_id in profile_ids:
        seen.setdefault(profile_id, None)

    profiles: list[SchemaProfile] = []
    missing: list[str] = []
    for profile_id in seen:
        profile = _repository.get_profile(tenant_id, profile_id)
        if profile is None:
            missing.append(profile_id)
            continue
        # The mounts `get_profile` ALREADY attached, from the profile's own partition. A fresh
        # `list_mounts(tenant_id, …)` returns nothing for a system profile, so every one of the
        # nine seeded catalog profiles compiled to zero mounts — and this route then refused its
        # own artifact with `SCHEMA-015` ("resolves to zero fields"). That refusal was correct
        # and its cause was three layers away: the profile resolved, the blocks resolved, the
        # majors resolved, and the mount table was empty.
        profiles.append(profile)
    if missing:
        raise SchemaNotFoundError(
            f"No profile(s) {sorted(missing)} in this tenant. Compiling the subset that "
            "resolved would produce a valid artifact for a smaller composition than was "
            "asked for, with nothing in the response to say so."
        )

    blocks: dict[str, Block] = {}
    versions: dict[str, BlockVersion] = {}
    for profile in profiles:
        for mount in profile.mounts:
            if mount.block_id not in blocks:
                block = _repository.get_block(tenant_id, mount.block_id)
                if block is None:
                    raise SchemaValidationError(
                        f"Mount {mount.mount_id!r} pins block {mount.block_id!r}, which does "
                        "not exist in this tenant.",
                        field="blockId",
                    )
                blocks[mount.block_id] = block
            token = f"{mount.block_id}@{mount.major}"
            if token not in versions:
                version = _repository.get_block_version(tenant_id, mount.block_id, mount.major)
                if version is None:
                    raise SchemaValidationError(
                        f"Mount {mount.mount_id!r} pins {token}, which does not exist. A "
                        "pinned major that is absent resolves to no fields, and an artifact "
                        "with no fields validates every document.",
                        field="major",
                    )
                versions[token] = version

    axes: dict[str, Axis] = {}
    for profile in profiles:
        if profile.axis_id and profile.axis_id not in axes:
            axis = _repository.get_axis(tenant_id, profile.axis_id)
            if axis is not None:
                axes[profile.axis_id] = axis

    return profiles, blocks, versions, axes


def _compile(tenant_id: str, profile_ids: list[str]) -> tuple[dict[str, Any], str, Any]:
    """Validate then compile. Returns ``(artifact, cache_key, cache_key_inputs)``.

    **Validation precedes compilation** because a non-composing set must produce an actionable
    diagnostic — one naming both sources and the contested path — rather than a JSON Schema
    compile failure, which is accurate and tells the author nothing about which two profiles
    disagree.
    """
    profiles, blocks, versions, axes = _load_profile_set(tenant_id, profile_ids)
    table = effective_mount_table(profiles)

    validate_profile_set(profiles, table, blocks=blocks, axes=axes)

    cache_key, inputs = compilation_cache_key(
        tenant_id=tenant_id,
        table=table,
        block_content_hashes={token: version.content_hash for token, version in versions.items()},
    )
    artifact = compile_composition(
        table,
        blocks=blocks,
        versions=versions,
        composition_id=cache_key,
        cache_key_inputs=inputs,
    )
    return artifact, cache_key, inputs


@app.post("/schemas/compositions/resolve")
def resolve_composition():
    """Compile a profile set to one artifact. ``200`` / ``409`` / ``422``.

    Auth: ``schemas:read``. Read-only despite being a ``POST``: the profile set is the request
    *body* because a set of ids does not fit a path segment, and nothing is persisted.

    The ``ETag`` is the compilation cache key, which is the honest validator here: two requests
    that would compile to the same artifact share it, and any change the key can see — a mount
    edit, a profile revision, a field edit inside a pinned major — moves it. The response also
    carries ``cacheKeyInputs``, so a **stale entry is detectable rather than merely
    improbable**: a caller can compare them against current inputs instead of discovering the
    staleness when a validation mysteriously disagrees with the mount table a human is reading.
    """
    context = get_current_context()
    body = parse_request_body(app, ResolveRequest)

    artifact, cache_key, inputs = _compile(context.tenant_id, body.profile_ids)

    response = json_response(
        {
            "contentHash": cache_key,
            "cacheKeyInputs": inputs.as_dict(),
            "artifact": artifact,
        },
        convert_case=False,
        app=app,
    )
    # The cache key IS the validator — recomputing a hash over the artifact bytes would give a
    # second identity for one thing, and the two would diverge the moment the compiler's output
    # formatting changed without its semantics changing.
    response.headers["ETag"] = compute_etag(cache_key)
    return response


@app.post("/schemas/compositions/validate")
def validate_composition_instance():
    """Validate an instance against a compiled profile set. Always ``200``.

    Auth: ``schemas:read``. Dry run — nothing persists.

    **A structurally invalid instance is still a 200** with ``valid: false``. The request
    succeeded; the instance is the thing that did not. Returning 422 for an invalid instance
    would conflate "your request was wrong" with "the document you asked me about is wrong",
    and a client cannot distinguish a malformed request from a successful negative answer.

    This is the route that replaces ``resolve_validate.py``'s hand-rolled walk. That walk
    **failed open** on an artifact: the artifact is ``$defs`` + ``$ref``, so a walk that does
    not follow references never reaches the fields a ``$ref`` introduces and reports the
    instance clean because it never looked. ``validate_instance`` runs a real Draft 2020-12
    validator, so ``$ref``, ``$defs`` and ``unevaluatedProperties`` are honoured rather than
    approximated.

    Failures are returned **all at once**, and grouped by the block that declared the violated
    rule. An author fixing one field at a time against a fail-fast validator does one deploy
    per field; and the ``_block`` stamp is what lets N mount-path errors aggregate as one block
    problem instead of N.
    """
    context = get_current_context()
    body = parse_request_body(app, ValidateRequest)

    artifact, cache_key, _inputs = _compile(context.tenant_id, body.profile_ids)
    failures = validate_instance(body.instance, artifact)
    grouped = group_failures_by_block(failures)

    return json_response(
        {
            "valid": not failures,
            "contentHash": cache_key,
            "errors": [
                {
                    "field": failure.path,
                    "rule": failure.rule,
                    "message": failure.message,
                    "block": failure.block or "",
                }
                for failure in failures
            ],
            # The grouping the stamp exists for. Root-level failures collect under
            # `<composition>` rather than an arbitrary block, because "the composition requires
            # this" and "this block requires this" are fixed in different places.
            "errorsByBlock": {
                block: len(block_failures) for block, block_failures in grouped.items()
            },
        },
        convert_case=False,
        app=app,
    )


@app.get("/schemas/blocks/<block_id>/dependents")
def get_block_dependents(block_id: str):
    """Reverse-dependency report for a block. ``200`` / ``404``.

    Auth: ``schemas:read``.

    Answers which mounts pin this block, at which major, in which profile, over every profile
    the caller can see (its tenant plus the SYSTEM catalog). This is the same scan the archive
    guard (``SCHEMA-049``) runs, so the report and the refusal cannot disagree.

    There is no second hop. ``profileSets`` used to be read from ``PROFILESET#`` dependency
    rows that nothing ever wrote, so it was always ``[]`` and implied a fact ("nothing resolves
    through these profiles") the service never measured. It was removed rather than kept
    empty.

    This is a **report, not a control**. A non-additive field edit is refused
    outright, so this surface informs a decision rather than guarding one — which is why it is
    a plain read with no precondition.

    **In a system-block context it does not disclose tenant-origin field names**
    11.7). That is the same rule the origin fence enforces on the write side, read here in its
    disclosure direction: a report that named tenant fields would leak across tenants through a
    surface nobody thinks of as a data path.
    """
    context = get_current_context()
    block = _repository.get_block(context.tenant_id, block_id)
    if block is None:
        raise SchemaNotFoundError(f"No block {block_id!r} in this tenant.")

    major_filter = (app.current_event.get_query_string_value("major") or "").strip()
    wanted_major = int(major_filter) if major_filter.isdigit() else None

    mounts = [
        {
            "mountId": pinning.mount.mount_id,
            "profileId": pinning.profile.profile_id,
            "major": pinning.mount.major,
            "path": pinning.mount.path,
        }
        for pinning in mounts_pinning(
            _repository.list_profiles(context.tenant_id), block_id, wanted_major
        )
    ]

    payload: dict[str, Any] = {"mounts": mounts}

    # The disclosure half. Only ever ADDED for a system block, and only ever
    # the system-origin names — the tenant ones are omitted entirely rather than redacted,
    # because a redaction marker still discloses how many there are.
    if block.origin is Origin.SYSTEM:
        payload["fieldNames"] = _disclosable_field_names(context.tenant_id, block_id)

    return json_response(payload, convert_case=False, app=app)


def _disclosable_field_names(tenant_id: str, block_id: str) -> list[str]:
    """System-origin field names on a system block's latest published major.

    Excluded **entirely**, not marked: a placeholder for each omitted tenant field would
    disclose how many a tenant has added, which is itself information about that tenant. The
    partition comes from ``origin_fence`` so the disclosure rule and the write-side fence
    cannot drift apart.
    """
    names: list[str] = []
    for version in _repository.list_block_versions(tenant_id, block_id):
        if not version.field_snapshot:
            continue
        system, _tenant = partition_by_origin(version.field_snapshot)
        disclosable = {field.field_id for field in system}
        names = [
            reference.name for reference in version.fields if reference.field_id in disclosable
        ]
    return sorted(names)


__all__ = [
    "ResolveRequest",
    "ValidateRequest",
    "get_block_dependents",
    "resolve_composition",
    "validate_composition_instance",
]
