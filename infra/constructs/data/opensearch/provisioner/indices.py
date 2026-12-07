"""OpenSearch index management."""

import json
import logging

from opensearchpy import OpenSearch
from opensearchpy.exceptions import RequestError

logger = logging.getLogger(__name__)
# Mirror handler.py's own logger level. This module is imported bare (`from
# indices import ...`) in the Lambda, so without this it inherits the root
# logger's WARNING default and every `logger.info(...)` here is dropped — only
# `logger.exception(...)` (ERROR) survives. That left the convergence SUCCESS
# and "write alias already exists — skipping" paths invisible in every
# environment, so an operator could see a convergence CONFLICT but never
# positively confirm a convergence success.
logger.setLevel(logging.INFO)


def index_body(index: dict) -> dict | None:
    """An index's ``{settings, mappings}`` body with its declared types intact.

    Bodies arrive as ``body_json`` — a JSON *string* — precisely because
    CloudFormation coerces every scalar in a custom resource's
    ``ResourceProperties`` to a string, recursively. OpenSearch tolerates that
    for index *settings* (it parses ``"1"`` as a shard count) but NOT for a
    ``knn_vector`` field's ``method.parameters``, which are strictly
    Integer-typed. A body that arrived through the property tree as
    ``{"m": "16"}`` fails index creation outright:

        mapper_parsing_exception: Failed to parse mapping [_doc]:
        value is not an instance of Integer for Integer parameter
        [ef_construction] ... [m]

    Parsing the string here restores exactly the types ``search_platform.py``
    declared. Coercing numeric-looking strings back to ints instead would be
    guesswork — nothing here can distinguish a shard count from a keyword
    field's ``null_value: "123"``.

    The legacy ``body`` key is still honoured, and that is not politeness: a
    CloudFormation ROLLBACK replays the PREVIOUS property set, so an environment
    rolling back from this provisioner revision hands this code the older shape.
    Refusing it would turn a recoverable failure into UPDATE_ROLLBACK_FAILED,
    which needs manual intervention to clear.
    """
    raw = index.get("body_json")
    if raw is not None:
        return json.loads(raw)
    return index.get("body")


def resolve_write_index(client: OpenSearch, alias_write: str) -> str:
    """Resolve the concrete index the write alias currently writes to.

    A rollover alias spans EVERY generation it has ever pointed at (e.g. both
    ``<name>-000001`` and ``-000002``), but exactly one member carries
    ``is_write_index: true`` — the index receiving documents now. A single-member
    alias (a stream that has never rolled over) has one obvious target whether or
    not it is flagged.

    This exists because ``put_mapping`` against an ALIAS fans out to every member
    index, including sealed older generations whose mapping must not — and often
    cannot — change. Convergence must target the live write index by name.
    """
    alias_map = client.indices.get_alias(name=alias_write)
    members = list(alias_map)
    if len(members) == 1:
        return members[0]
    for index_name, meta in alias_map.items():
        if meta.get("aliases", {}).get(alias_write, {}).get("is_write_index") is True:
            return index_name
    # Multiple members and none flagged as the write index: an ambiguous state
    # that ISM rollover does not produce. Fall back to the alias so behaviour is
    # no worse than before rather than raising inside a non-fatal converge path.
    logger.warning(
        "Write alias %s spans %d indices with no is_write_index flag; "
        "falling back to the alias for convergence",
        alias_write,
        len(members),
    )
    return alias_write


def create_rollover_index(
    client: OpenSearch,
    index_name: str,
    alias_write: str,
    alias_read: str,
    mappings: dict | None = None,
) -> str:
    """Create the initial rollover index with write + read aliases, or converge it.

    Only creates if the write alias does not already point to an index. Settings
    and mappings for a NEW index come from the matching index template.

    ``mappings`` is what makes a template change reach an environment that is
    already deployed. A template governs index CREATION only, so on a live
    stream the write index keeps whatever mapping it was born with: adding a
    field to the template fixes fresh accounts and does nothing for existing
    ones until the next rollover, which on a low-volume audit stream may be
    months away. That gap is not theoretical — the audit index worker promotes
    ``performed_by``/``severity`` to the top level, the template's
    ``dynamic: strict`` did not declare them, and every actor-attributed event
    was rejected with 400. Shipping only the template fix would have left every
    deployed environment still rejecting them.

    Supplying ``mappings`` applies them to the current write index with
    ``put_mapping``, which is idempotent and additive-safe: OpenSearch accepts a
    new field on a live index and rejects only an incompatible type change on a
    field that already holds documents. Omitting it preserves the previous
    create-or-skip behaviour exactly, so streams that do not need convergence
    are unaffected.

    Returns:
        ``"created"``, ``"converged"``, ``"unchanged"``, or ``"conflict"``.
    """
    if client.indices.exists_alias(name=alias_write):
        if not mappings:
            logger.info("Write alias %s already exists — skipping", alias_write)
            return "unchanged"
        # Converge against the CONCRETE write index, never the write alias. After
        # a rollover the alias spans every generation it has pointed at, and
        # `put_mapping` on an alias applies to ALL of them — so a type change like
        # object → flat_object would be attempted on the sealed `-000001` too and
        # 400 with an illegal-merge, even though only the live write index needs
        # it. Resolving `is_write_index` targets exactly the index receiving
        # documents now, which is what convergence is for.
        write_index = resolve_write_index(client, alias_write)
        try:
            client.indices.put_mapping(index=write_index, body=mappings)
            logger.info("Converged mapping on write index %s (alias %s)", write_index, alias_write)
            return "converged"
        except RequestError:
            # Deliberately NOT fatal, matching create_index_if_not_exists: a live
            # index whose field types have drifted cannot be fixed in place, and
            # failing here would block every deploy of the data plane on it. Loud
            # so an operator acts. Now that convergence targets the concrete write
            # index, a conflict here means the ACTIVE write index itself holds an
            # incompatible type, so a rollover genuinely resolves it — mints a fresh
            # index from the corrected template. (Targeting the alias made this
            # advice counterproductive: a rollover only added another generation
            # while the sealed old index stayed on the alias and reproduced the
            # error every deploy.)
            logger.exception(
                "Mapping convergence CONFLICT on write index %s (alias %s) — an "
                "existing field type is incompatible. Roll the stream over to mint a "
                "fresh index from the current template.",
                write_index,
                alias_write,
            )
            return "conflict"

    client.indices.create(
        index=index_name,
        body={
            "aliases": {
                alias_write: {"is_write_index": True},
                alias_read: {},
            }
        },
    )
    logger.info(
        "Created rollover index %s (write alias=%s, read alias=%s)",
        index_name,
        alias_write,
        alias_read,
    )
    return "created"


def ensure_aliases(client, index_name: str, aliases: list[str]) -> str:
    """Point one or more stable aliases at ``index_name``, idempotently.

    Used by the Search projections, which are revision-named
    (``asset-search-000001``) behind stable read/write aliases from creation:
    Search reads ``asset-search-read``, indexers write ``asset-search-write``.
    The aliases exist so a FUTURE mapping change is a rebuild-and-repoint rather
    than a coordinated rename across every consumer.

    Unlike :func:`create_rollover_index` this does not set ``is_write_index`` —
    a projection alias resolves to exactly one index at a time, and a write
    alias with a single target needs no write-index designation. Repointing an
    alias during a future cutover is an atomic ``update_aliases`` action; this
    function only guarantees the alias exists on the current revision.

    Returns ``"created"``, ``"unchanged"``, or ``"repointed"``.
    """
    outcome = "unchanged"
    for alias in aliases:
        if not client.indices.exists_alias(name=alias):
            client.indices.put_alias(index=index_name, name=alias)
            logger.info("Created alias %s → %s", alias, index_name)
            outcome = "created" if outcome == "unchanged" else outcome
            continue
        # Alias exists — confirm it points at this revision. A stale alias on a
        # superseded revision is a silent correctness bug (queries would read
        # the old mapping), so repoint it rather than leaving it.
        existing = client.indices.get_alias(name=alias)
        if index_name in existing:
            logger.info("Alias %s already points at %s", alias, index_name)
            continue
        client.indices.update_aliases(
            body={
                "actions": [
                    *[{"remove": {"index": i, "alias": alias}} for i in existing],
                    {"add": {"index": index_name, "alias": alias}},
                ]
            }
        )
        logger.warning("Repointed alias %s from %s to %s", alias, sorted(existing), index_name)
        outcome = "repointed"
    return outcome


def verify_index_meta(client, index_name: str, expected_meta: dict) -> str:
    """Check a live index's ``_meta`` against the declaration that owns it.

    Exists because a vector index is the one kind in this repo that **cannot be
    converged**. ``index.knn``, the ``knn_vector`` dimension, ``space_type``,
    engine and HNSW parameters are all creation-time-only in OpenSearch, so
    ``put_mapping`` — the mechanism every other index heals with — physically
    cannot change any of them. An index whose geometry disagrees with its
    declaration is therefore permanently wrong, and the only remedy is minting a
    new revision and repointing the aliases.

    That failure is otherwise **silent**. A dimension mismatch surfaces as
    rejected writes on a path nobody watches; a metric mismatch does not surface
    at all — cosine scores read as inner-product scores are still numbers, still
    ranked, and merely wrong. ``_meta`` is the only place the intended geometry is
    recorded on the index itself, which makes comparing it the one available
    deploy-time detector.

    Deliberately NOT fatal, matching every other convergence path here: raising
    would block the entire data plane's deploy on an index that is already
    broken, including the very deploy that ships the corrected declaration. Loud
    so an operator acts.

    Returns:
        ``"match"``, ``"drift"``, ``"absent"`` (index or ``_meta`` missing), or
        ``"unknown"`` if the mapping could not be read.
    """
    try:
        if not client.indices.exists(index=index_name):
            return "absent"
        mapping = client.indices.get_mapping(index=index_name)
    except RequestError:
        logger.exception("Could not read mapping for %s to verify geometry", index_name)
        return "unknown"

    live_meta = (mapping.get(index_name, {}).get("mappings", {}) or {}).get("_meta")
    if not live_meta:
        # Pre-`_meta` index. Its geometry is unverifiable, which for a vector
        # index means unknowable — worth saying out loud rather than passing.
        logger.warning(
            "Index %s carries no mappings._meta, so its geometry cannot be verified "
            "against the declaration. If this is a vector index it predates the "
            "vector plane and should be re-minted at a new revision.",
            index_name,
        )
        return "absent"

    # Only the fields that are creation-time-immutable are compared. `revision`
    # and the descriptive fields are expected to move — a revision bump is the
    # sanctioned way to change geometry, and flagging it would make the signal
    # fire on exactly the action that fixes it.
    keys = ("dimension", "similarity_metric", "modality", "representation", "granularity")
    differences = {
        key: (live_meta.get(key), expected_meta.get(key))
        for key in keys
        if key in expected_meta and live_meta.get(key) != expected_meta.get(key)
    }
    if not differences:
        return "match"

    logger.error(
        "GEOMETRY DRIFT on %s — live mappings._meta disagrees with the declaration on "
        "%s (shown as live vs declared). These fields are creation-time-only in "
        "OpenSearch and CANNOT be converged: mint a new revision from the current "
        "declaration and repoint the read/write aliases to it. Until then, reads "
        "against this index answer with the wrong geometry.",
        index_name,
        differences,
    )
    return "drift"


def create_index_if_not_exists(client, index_name: str, body: dict | None = None) -> str:
    """Create an index with its known mapping, or converge an existing one onto it.

    ``body`` lets a caller supply explicit ``settings``/``mappings`` so the
    index is created with a deterministic mapping (e.g. the assets search index
    needs keyword type/sub-type/facet fields + date timestamps so sorting and
    term filters don't fail). When omitted, a minimal default body is used and
    field types are inferred dynamically.

    When the index already exists and an explicit ``mappings`` body is supplied,
    the mapping is applied idempotently with ``put_mapping`` so every full
    deploy converges the index onto the known schema — including an index that
    was created before the mapping existed (e.g. a pre-template ``assets-0001``
    whose ``asset_id`` was never mapped, which makes sort queries 400). Applying
    an unchanged mapping is a no-op; OpenSearch only rejects incompatible type
    changes on fields that already hold documents.

    Returns:
        ``"created"``, ``"converged"``, ``"unchanged"``, or ``"conflict"``.
    """
    if not client.indices.exists(index=index_name):
        client.indices.create(
            index=index_name,
            body=body
            or {
                "settings": {"number_of_shards": 1, "number_of_replicas": 1},
                "mappings": {"properties": {}},
            },
        )
        logger.info("Created index %s (%s mapping)", index_name, "explicit" if body else "default")
        return "created"

    # Index already exists — ensure the known mapping is applied. Bodyless
    # indices keep dynamic mapping (no-op here).
    mappings = (body or {}).get("mappings")
    if mappings:
        try:
            client.indices.put_mapping(index=index_name, body=mappings)
            logger.info("Applied known mapping to existing index %s", index_name)
            return "converged"
        except RequestError as exc:
            # Mapping conflict — the live index has already drifted (e.g. a
            # field dynamic-mapped to an incompatible type before the explicit
            # schema existed). Types are immutable on a live index, so
            # convergence is impossible in place; only a rebuild heals it.
            # Deliberately NOT fatal: failing here would block every deploy of
            # the data plane on an index that is already broken — including
            # the very deploy that ships the reindex self-heal. Loud so
            # operators act on it.
            logger.error(
                "Mapping convergence CONFLICT on existing index %s — the index has "
                "drifted and cannot be fixed in place. Invoke the owning search "
                'indexer with {"action": "reindex"} to drop and rebuild it from '
                "the source of truth. Error: %s",
                index_name,
                exc,
            )
            return "conflict"
    return "unchanged"
