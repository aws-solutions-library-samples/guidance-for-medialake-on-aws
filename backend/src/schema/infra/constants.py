"""Schema Service runtime constants.

Used by Lambda handlers at runtime. CDK-level constants live in
infra/constants.py at project root.
"""

# DynamoDB table (resolved from env var at runtime)
TABLE_NAME_ENV_VAR = "SCHEMA_TABLE_NAME"

# EventBridge source
EVENT_SOURCE = "media-lake.schema"

# ID prefixes
FIELD_PREFIX = "fld-"

# GSI names
GSI1 = "GSI1"
GSI2 = "GSI2"

# Reserved sentinel tenant id for the seeded platform ("system") catalog. Records
# carrying this tenant_id live in the system partition so the seeder's IAM
# dynamodb:LeadingKeys condition can fence its writes.
SYSTEM_TENANT_ID = "SYSTEM"
# Upper bound on the seeded catalog when it is read UNPAGED alongside a tenant's own records.
# A guard against a runaway seed turning a list read into a full-partition scan — not a target.
#
# **It must stay comfortably above the real catalog, and exceeding it fails SILENTLY.** The
# system read is unpaged, so when the catalog outgrows this the list route returns the first
# `MAX_SYSTEM_CATALOG_SIZE` system records and reports `hasMore: false` — a truthful-looking
# answer that is short. Point reads keep working (`get_field` is a direct read), so a block
# referencing a truncated field resolves correctly while no picker ever offers it.
#
# Raised from 100, which took the field catalog from 59 to 125 by absorbing the
# ontology the 29 shipped schema templates used to declare inline. At 100 exactly 25 fields
# became invisible, and the only symptom was a field picker missing rows.
# `tests/schema/infra/test_the_system_catalog_fits_its_read_cap.py` now fails when the catalog
# gets within its headroom, so the next growth is a build failure rather than a missing row.
#
# Raised from 500 to 700 when the production model's fields took the field catalog to 276,
# past the 250 the test's 50% headroom allows.
MAX_SYSTEM_CATALOG_SIZE = 700
# Upper bound on ONE partition's records of one type when a catalog list route reads them.
#
# The tenant read and the system read both follow `LastEvaluatedKey` to the end, because the
# list routes filter and sort the whole set in memory and then slice a page (`api/paging.py`).
# A single `Limit`-ed query made a tenant's 201st field unreachable while the response said
# `hasMore: false`. Paging to the end needs a ceiling so a runaway partition cannot turn a list
# read into an unbounded scan, and hitting it raises `CatalogTooLargeError` (SCHEMA-066): the
# route refuses rather than returning a prefix that looks complete.
MAX_TENANT_CATALOG_SIZE = 2000

# ---------------------------------------------------------------------------
# Resolver-routing registry — mirror of infra/constants/_services/schema.py's
# SchemaService.ResolverRoutes.ROUTES.
#
# The CDK constants package (infra/constants) is the *authoritative* source
# of this map (per the Tech Plan resolver-routing convention). Domain code
# cannot import from infra/constants (domain-layer purity — AGENTS.md), so
# the map is duplicated here byte-for-byte with a pinned-in-tests parity
# check keeping the two copies honest.
#
# NEVER hardcode a resolver route by type — the map is keyed per *kind*
# (``entityType``/``asset``/``collection``), never per specific type name.
# ---------------------------------------------------------------------------

# Kind labels used verbatim in the capabilities document's ``kind`` field. Type-name → kind is decided by the compiler:
#   scope == "entity"    → KIND_ENTITY_TYPE
#   scope == "asset"     → "asset"       (resourceFamily)
#   scope == "collection"→ "collection"  (resourceFamily, dormant)
KIND_ENTITY_TYPE = "entityType"
KIND_RESOURCE_FAMILY = "resourceFamily"

# The routing map. ``None`` means dormant → the doc emits ``resolver: null``
# for that kind but still lists the type so consumers render it as defined.
#
# Division of labor: template = candidate retrieval (free-text); the composer
# verifies the matched key's field equality client-side — never a silent
# first-hit guess. The ``{key}`` placeholder is deliberately absent: the
# consumer endpoints (``GET /entities`` ``q``/``type``, ``GET /search`` ``q``)
# do free-text/multi-field matching, so per-key precision is enforced by the
# frontend match verification, not by a ``{key}={value}`` query param the
# endpoints do not accept.
RESOLVER_ROUTES: dict[str, dict[str, str] | None] = {
    KIND_ENTITY_TYPE: {
        "service": "entity",
        "endpointTemplate": "entities?type={type}&q={value}",
    },
    "asset": {
        "service": "search",
        "endpointTemplate": "search?q={value}",
    },
    "collection": None,
}


# ===========================================================================
# Key model — blocks, majors, mounts, profiles, axes
# ===========================================================================
# The point: the retired templates above were **dead strings**. The
# repository re-implemented each one as an f-string at the call site, so the two
# copies drifted with nothing to notice. Every template below is imported and
# formatted by ``infra/record_repository.py`` — and a test asserts the module
# builds no key from a literal, so a future f-string shortcut fails rather than
# quietly forking the key model again.
#
# The identity correction: **the id IS the key.** the retired model needed a
# ``SCHEMAID#{id}`` lookup row and two-to-three GetItems to resolve a definition
# by id, plus an extra write on every create and update to keep that row in
# step, because identity was ``(scope, grain, name)`` — none of which the caller
# holds. A block id, profile id, axis id or field id resolves in ONE GetItem
# here, and there is no lookup row to maintain or to fall out of date.

# -- record type discriminators (the ``Type`` attribute, and GSI1's partition) --
TYPE_FIELD = "Field"
TYPE_BLOCK = "Block"
TYPE_BLOCK_VERSION = "BlockVersion"
TYPE_BLOCK_CONFIG = "BlockConfig"
TYPE_MOUNT = "Mount"
TYPE_PROFILE = "SchemaProfile"
TYPE_AXIS = "Axis"
TYPE_NAMESPACE_CLAIM = "NamespaceClaim"
TYPE_DEPENDENT = "Dependent"
TYPE_PATH_REMOVAL = "PathRemoval"

# -- base-table sort keys ---------------------------------------------------
SK_FIELD = "FIELD#{field_id}"
SK_BLOCK = "BLOCK#{block_id}"
# A major sorts under its own block, so ``begins_with(SK, "BLOCK#{id}")``
# returns the block and every one of its majors in one query, and
# ``begins_with(SK, "BLOCK#{id}#MAJOR#")`` returns just the majors in ascending
# order. The major is zero-padded for exactly that ordering — ``MAJOR#10``
# sorts before ``MAJOR#2`` unpadded.
SK_BLOCK_VERSION = "BLOCK#{block_id}#MAJOR#{padded_major}"
SK_BLOCK_VERSION_PREFIX = "BLOCK#{block_id}#MAJOR#"
# Per-tenant instance-plane configuration for a block. Sorts beneath the
# block for the same reason, and outside the ``#MAJOR#`` prefix so a major
# listing never has to filter it out.
SK_BLOCK_CONFIG = "BLOCK#{block_id}#CONFIG"
SK_PROFILE = "PROFILE#{profile_id}"
# A mount is keyed on ``(profileId, path)`` — the path, NOT the block id,
# because "which block sits here" is the question a path answers and two blocks
# at one path is conflict class 4. The root mount's path is the empty string,
# which sorts first.
SK_MOUNT = "PROFILE#{profile_id}#MOUNT#{path}"
SK_MOUNT_PREFIX = "PROFILE#{profile_id}#MOUNT#"
# A slot mount has no authored path — its absolute path is derived per parent
# mount — so it keys on the tuple that IS its identity.
SK_SLOT_MOUNT = "PROFILE#{profile_id}#SLOT#{parent_block_id}#{slot_name}#{block_id}"
SK_SLOT_MOUNT_PREFIX = "PROFILE#{profile_id}#SLOT#"
SK_AXIS = "AXIS#{axis_id}"
# Namespace uniqueness (SCHEMA-043) is a conditional put on a claim row, never a
# GSI read followed by a write: a GSI is neither unique nor strongly consistent,
# so two concurrent creates would both read "free" and both succeed.
SK_NAMESPACE_CLAIM = "NSCLAIM#{namespace}"
# Reverse-dependency index rows. **Key design and semantics are owned by story
# 7.3** — the shape is fixed here so the key model is settled in one place, and
# 7.3 decides what is written into it and what a two-hop query means.
SK_DEPENDENT = "DEPENDENT#{target}#{dependent}"
SK_DEPENDENT_PREFIX = "DEPENDENT#{target}#"
# One recorded mount removal (``PathRemovalRequested``). The profile revision AFTER the
# delete is in the key, so a mount re-created under the same id and removed again is a
# second record rather than an overwrite, and a redelivered event is a no-op.
SK_PATH_REMOVAL = "PATHREMOVAL#{profile_id}#{mount_id}#{profile_revision}"

# -- GSI1: list a record kind, filtered by status ---------------------------
# ``GSI1SK`` loses the retired model's ``GRAIN#`` prefix: grain is gone, and plane
# is intrinsic to the block rather than a listing axis. It KEEPS the status,
# deliberately — the status-rewrite coupling that requires a lifecycle change to
# rewrite this key in the same UpdateItem is preserved on purpose, because a
# status written without its key leaves the record listed under its old status
# forever.
GSI1PK_RECORDS = "TENANT#{tenant_id}#TYPE#{record_type}"
GSI1SK_STATUS_NAME = "STATUS#{status}#NAME#{name}"
#: The composite ``name`` segment for a major's GSI1 listing key. A template
#: rather than an inline f-string so no key fragment — not even a separator — is
#: spelled outside this module.
GSI1_NAME_BLOCK_MAJOR = "{block_id}#{padded_major}"

# -- GSI2: resolve a block by its namespace --------------------------------
# ``GSI2PK`` loses the retired model's ``{scope}`` segment. A namespace is unique
# per tenant on its own; including the scope meant the same namespace could be
# claimed once per scope, which is precisely the collision the ``_block`` stamp
# cannot express.
GSI2PK_NAMESPACE = "TENANT#{tenant_id}#NS#{namespace}"
GSI2SK_MAJOR = "MAJOR#{padded_major}"
#: Sort value for the block record itself, so it sorts before every major of it.
GSI2SK_BLOCK = "BLOCK"
