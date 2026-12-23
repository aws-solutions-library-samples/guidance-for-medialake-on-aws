"""Pure key builders for the four-axis single-table layout.

PK = TENANT#{t}#ASSET#{assetId}; SK rows under the asset; one overloaded GSI1
(HASH# / REFASSET#; the LOC# identity form is retired: the LOCPTR partition answers
"which asset holds this location"). get-asset-tree (see repository.get_asset_tree) reads exactly
``GetItem META#CORE``, ``Query begins_with REP#`` and ``Query begins_with REL#``: the
``REP#`` range holds only representation META, component and location rows (history
is on the REPHIST partition, embedded blocks on EMB), so no filter is needed. Source
renditions have their own range inside it, ``REP#rep-rend-``
(:func:`sk_source_rendition_range_prefix`).
"""

from domain.source_renditions import SOURCE_RENDITION_REP_PREFIX


def asset_pk(tenant_id: str, asset_id: str) -> str:
    return f"TENANT#{tenant_id}#ASSET#{asset_id}"


def sk_meta_core() -> str:
    return "META#CORE"


def sk_meta_version(namespace: str, n: int) -> str:
    """Immutable copy-on-write version of one asset-scope metadata namespace.

    Zero-padded so the SK range also sorts numerically —
    correct DB ordering/pagination up to 10^12 versions.
    """
    return f"META#NS#{namespace}#VERSION#{n:012d}"


def sk_meta_alias(namespace: str) -> str:
    """Per-(asset, namespace) alias map row (production/candidate/draft/latest)."""
    return f"META#NS#{namespace}#ALIAS"


# Reserved pseudo-asset-id for tenant-level embedded config.
# Real asset ids are uuid-minted and can never equal this literal, so the
# config partition rides the existing table + tenant isolation structurally.
EMBEDDED_CONFIG_ASSET_ID = "__embedded_config__"


def sk_embedded_pinsets() -> str:
    """Tenant ★ pin-set override row (under the reserved config partition)."""
    return "PINSETS"


# Embedded standards blocks live on the ``EMB`` partition (``emb_pk`` below); their sort
# keys are ``sk_emb_block`` / ``sk_emb_part``. Representation versions live on
# ``REPHIST`` (``rephist_pk`` / ``sk_rephist``), and each representation's in-flight
# requests and derivative slots on ``REPSTATE`` (``repstate_pk``). None of them has a
# ``REP#`` row, so ``REP#`` holds only META, components and locations.


def sk_embedding_set(embedding_set_id: str) -> str:
    """EmbeddingSet provenance record.

    One row per deterministic embedding-set identity under the asset
    partition. Excluded from ``get_asset_tree`` by ``entity_type``
    (``embedding_set``) — a heavily embedded asset must not flood
    ``GET /assets/{id}``. Disjoint from every other family by the
    ``EMBSET#`` prefix.
    """
    return f"EMBSET#{embedding_set_id}"


# ---------------------------------------------------------------------------
# Segment plane: the chunk-keyed lane (see the lane keys at the end of this module).
# The former ``SEGALIAS#`` / ``SEGVER#`` / ``SEGMENT#`` families under the asset
# partition are deleted, not shimmed.
# ---------------------------------------------------------------------------


def sk_source_rendition_range_prefix() -> str:
    """``REP#rep-rend-``: the key range of an asset's source rendition rows only.

    ``SOURCE_RENDITION_REP_PREFIX`` (re-exported here) is owned by
    ``domain/source_renditions.py``, which derives every rendition id.
    """
    return f"REP#{SOURCE_RENDITION_REP_PREFIX}"


def sk_representation(rep_id: str) -> str:
    return f"REP#{rep_id}#META"


def sk_representation_removal(rep_id: str, rev: int) -> str:
    """The removal record of one committed remove: the files that remove recorded.

    Keyed by the asset ``rev`` the remove committed, so a later remove of the same
    representation id (ids can repeat) writes its own record and never overwrites one.

    Outside the ``REP#`` range on purpose, so the tree read never sees it and it never reads
    as a live row. Written by the transaction that commits the remove; the trash purge worker
    deletes the listed files and then this row.
    """
    return f"REPREMOVED#{rep_id}#{int(rev):012d}"


def sk_component(rep_id: str, comp_id: str) -> str:
    return f"REP#{rep_id}#COMP#{comp_id}"


def sk_location(rep_id: str, comp_id: str, loc_id: str) -> str:
    return f"REP#{rep_id}#COMP#{comp_id}#LOC#{loc_id}"


#: The sort-key family of external (Original) locations. Kept outside ``REP#`` on purpose:
#: every reader of the ``REP#`` range (the asset tree, a representation's subtree, version
#: snapshots, pruning, downloads, resolve, tiering) reads bytes or hands rows to something
#: that does, and an Original is a record only. Only ``AssetRepository.list_locations``
#: with ``include_external=True`` and ``get_asset_tree`` with ``include_external=True``
#: read this range.
SK_EXTERNAL_LOCATION_PREFIX = "EXTLOC#"


def sk_external_location(rep_id: str, comp_id: str, loc_id: str) -> str:
    """An Original location on component ``comp_id`` (``origin: external``)."""
    return f"{SK_EXTERNAL_LOCATION_PREFIX}{sk_location(rep_id, comp_id, loc_id)}"


def repstate_pk(tenant_id: str, asset_id: str) -> str:
    """Per-representation state rows (restore, placement, derivative slots), out of REP#.

    Sort keys are ``{rep}#RESTORE``, ``{rep}#TIER`` and ``{rep}#SRC#{source_version_id}``.
    """
    return f"{asset_pk(tenant_id, asset_id)}#REPSTATE"


def sk_restore_request(rep_id: str) -> str:
    """The representation's restore request: at most one in flight.

    One row per representation, so a second request while a copy is pending is
    refused with a conditional write instead of copying the bytes twice.
    """
    return f"{rep_id}#RESTORE"


def sk_placement_request(rep_id: str) -> str:
    """The representation's placement or retrieval request: at most one in flight.

    One row per representation, claimed with a
    conditional write so two changes never fight over the same object.
    """
    return f"{rep_id}#TIER"


#: GSI1 partition of every open placement / retrieval request, across tenants, so the
#: storage-tier sweep can find what to re-check without scanning. Removed when the
#: sweep settles the row; the set is small (requests in flight), so one partition is fine.
GSI1_OPEN_PLACEMENT_REQUESTS = "TIERREQ#OPEN"


def user_retrievals_pk(tenant_id: str, user_id: str) -> str:
    """The retrievals one user asked for (the ``/me`` card), newest first by SK.

    A pointer per request, not the request itself: the ``{rep}#TIER`` row stays the
    one source of truth and the pointer only says where to look. It expires with
    ``purge_at`` once the retrieved copy can no longer be readable.
    """
    return f"TENANT#{tenant_id}#USER#{user_id}#RETRIEVALS"


def sk_user_retrieval(requested_at: str, asset_id: str, rep_id: str) -> str:
    return f"REQ#{requested_at}#{asset_id}#{rep_id}"


def tier_bulk_pk(tenant_id: str, bulk_id: str) -> str:
    """A bulk placement request: META + one row per item."""
    return f"TENANT#{tenant_id}#TIERBULK#{bulk_id}"


def sk_tier_bulk_meta() -> str:
    return "META"


def sk_tier_bulk_item(index: int) -> str:
    return f"ITEM#{index:06d}"


def tier_bulk_request_pk(tenant_id: str, request_id: str) -> str:
    """The client's ``requestId`` → bulk id claim, so a retried bulk is answered from the
    one already made."""
    return f"TENANT#{tenant_id}#TIERBULKREQ#{request_id}"


#: GSI1 partition of every bulk still open, so the sweep can re-evaluate it.
GSI1_OPEN_TIER_BULKS = "TIERBULK#OPEN"


def sk_derivative_slot(rep_id: str, source_version_id: str) -> str:
    """A derived representation's render for one source version."""
    return f"{rep_id}#SRC#{source_version_id}"


def sk_derivative_slot_prefix(rep_id: str) -> str:
    return f"{rep_id}#SRC#"


def sk_seq() -> str:
    """The asset's search projection counter (``doc_seq``).

    A separate item, never on ``META#CORE``: the segment indexer's stream filter matches
    every ``META#CORE`` write, so a counter there would retrigger it on every reindex.
    """
    return "SEQ"


def tenant_erasing_key(tenant_id: str) -> dict[str, str]:
    """The marker row the assets erasure worker writes when a tenant's erasure begins.

    Lives beside the sweep's checkpoints (``TENANTERASURE#{tenant}``), outside the
    tenant's own partitions, and is removed once both sweeps are done. The indexers read
    it to tell a write that lost a race with the erasure from a real missing index.
    """
    return {"PK": f"TENANTERASURE#{tenant_id}", "SK": "ERASING"}


#: Seconds the erasure tombstone stands after the erasure began. Longer than any retry window
#: of an in-flight connector event; short enough that a tenant id deleted and created again
#: is writable the next day.
TENANT_ERASED_TTL_SECONDS = 24 * 3600


def tenant_erased_key(tenant_id: str) -> dict[str, str]:
    """The tombstone the assets erasure worker leaves for a tenant whose erasure began.

    Unlike the marker (``tenant_erasing_key``) it is not removed when the sweeps finish:
    a connector event that reaches the assets domain after the tenant's rows are gone is
    refused against it. It carries ``purge_at`` (``TENANT_ERASED_TTL_SECONDS``), so the table's
    TTL removes it. It is outside every tenant prefix, so no sweep touches it.
    """
    return {"PK": f"TENANTERASURE#{tenant_id}", "SK": "ERASED"}


def sk_hold(hold_id: str) -> str:
    """Immutable history row of one asset hold (placed/released actor, reason, reference)."""
    return f"HOLD#{hold_id}"


def sk_hold_prefix() -> str:
    return "HOLD#"


def sk_edition(n: int) -> str:
    return f"EDITION#{n}"


def sk_relationship(edge_type: str, relationship_id: str) -> str:
    """The edge row's sort key. **Identity is the minted ``relationship_id``**.

    It used to be ``REL#{edge_type}#{target_asset_id}``, which made
    ``(edge_type, source, target)`` the identity — and that is exactly what stops
    E9 from being expressible: two independently revocable licence contracts from
    one asset to one distributor are two edges, and under the old key the second
    one cannot exist. It would silently overwrite the first.

    The minted id also matches the shape the **entity** plane already publishes
    (``RelationshipCreated{ relationship_id, … }`` and
    ``delete_relationship(tenant, entity_id, relationship_id)``), so the two
    planes stop disagreeing about what an edge *is*.

    Uniqueness of ``(edge_type, source, target)`` does not disappear — it becomes a
    **per-type policy** enforced by :func:`sk_relationship_claim`. For
    ``single_instance`` types that preserves today's behaviour exactly.
    """
    return f"REL#{edge_type}#{relationship_id}"


def sk_relationship_claim(edge_type: str, target_asset_id: str) -> str:
    """The claim row that enforces ``single_instance`` uniqueness per edge type.

    A separate row rather than a uniqueness index, because DynamoDB has no unique
    secondary key: this row's primary key *is* the constraint, and a conditional
    put is the only way two concurrent creates cannot both succeed. A
    read-then-write would let both pass.

    Only written for ``single_instance`` types (``DUPLICATE_OF``).
    A ``multi_instance`` type writes no claim, which is what permits N
    independently revocable edges to one target.
    """
    return f"RELCLAIM#{edge_type}#{target_asset_id}"


def locptr_pk(tenant_id: str, provider: str, uri: str) -> str:
    """Base-table identity pointer: strongly-consistent, standalone item.

    Resolved via a ``ConsistentRead`` GetItem — never a GSI. Supersedes the earlier
    ``LOC#``-for-identity (Location rows no longer project ``GSI1 LOC#``).
    """
    return f"TENANT#{tenant_id}#LOCPTR#{provider}#{uri}"


def sk_locptr() -> str:
    return "LOCPTR"


def hashclaim_pk(tenant_id: str, connector_id: str, crc: str) -> str:
    """Per-connector content claim: the within-connector concurrent-duplicate guard.

    Conditionally Put (``attribute_not_exists``) inside the mint transaction so two
    concurrent same-content, different-key registrations in one connector cannot both mint.
    """
    return f"TENANT#{tenant_id}#HASHCLAIM#{connector_id}#{crc}"


def sk_hashclaim() -> str:
    return "HASHCLAIM"


def review_candidate_pk(tenant_id: str, candidate_id: str) -> str:
    """Quarantined duplicate-review candidate in the dedicated review store.

    Tenant-partitioned; separate table from the main asset model and the DLQ Human Review
    store. Invisible to every app surface until a human promotion.
    """
    return f"TENANT#{tenant_id}#REVIEW#{candidate_id}"


def sk_review_candidate() -> str:
    return "CANDIDATE"


def gsi1_review(tenant_id: str) -> str:
    """GSI1 partition for tenant-scoped candidate listing."""
    return f"TENANT#{tenant_id}#REVIEW"


def gsi1_location(tenant_id: str, provider: str, uri: str) -> str:
    # RETAINED for reference only. LOC# is retired for identity: identity is the
    # base-table LOCPTR (see locptr_pk). Location rows no longer project this.
    return f"TENANT#{tenant_id}#LOC#{provider}#{uri}"


def gsi1_hash(tenant_id: str, algorithm: str, value: str) -> str:
    return f"TENANT#{tenant_id}#HASH#{algorithm}:{value}"


def gsi1_refasset(tenant_id: str, target_asset_id: str) -> str:
    return f"TENANT#{tenant_id}#REFASSET#{target_asset_id}"


def namespace_eligibility_pk(tenant_id: str) -> str:
    """Partition holding every segment namespace's search eligibility for a tenant.

    One partition per tenant, one item per namespace, so the segment indexer loads the
    whole projection with a single Query and then answers per-lane questions in memory.
    A per-namespace partition would turn one read into one-per-lane on a hot path for no
    benefit — the projection is small and read in full every time.

    Sits in the assets table alongside the other non-asset families (``LOCPTR``,
    ``HASHCLAIM``, ``REVIEW``) rather than in a new table: the indexer already holds a
    read grant here, so a new table would add an env var, an IAM grant and a VPC concern
    to store a few rows per tenant.
    """
    return f"TENANT#{tenant_id}#NSELIGIBILITY"


def sk_namespace_eligibility(namespace: str) -> str:
    return f"NAMESPACE#{namespace}"


# ---------------------------------------------------------------------------
# Provenance declarations — a writer's stamp for bytes it is about to put in a
# connector-watched location, consumed by the registration that mints/attaches
# them. Own partition per tenant, disjoint from every asset partition, so no
# asset-scoped stream consumer ever classifies one.
# ---------------------------------------------------------------------------


def provenance_declaration_pk(tenant_id: str) -> str:
    return f"TENANT#{tenant_id}#PROVDECL"


def sk_provenance_declaration(storage_uri: str) -> str:
    import hashlib

    return "URI#" + hashlib.sha256(storage_uri.encode("utf-8")).hexdigest()


#: Width of a claim's zero-padded start: the longest nanosecond string
#: ``domain.media_timeline.NS_PATTERN`` accepts (25 digits), so the sort key orders
#: numerically and a ``BETWEEN`` over starts is a time range.
DERIVED_CLAIM_START_WIDTH = 25


def sk_derived_claim(rule_id: str, start: str) -> str:
    """The claim that names one derived asset of a source: ``(rule, start)``.

    Written under the SOURCE asset's partition by a conditional put before the derived
    asset is minted, so a retried or concurrent registration of the same derivation
    resolves to the asset the first writer made (``domain.derivation``). The start is
    zero-padded so the claims of one rule sort by time, which is what lets window
    placement read ``BETWEEN DERIVED#{rule}#0 AND DERIVED#{rule}#{window_end}``
    instead of every incoming edge of the source.
    """
    return f"{sk_derived_claim_prefix(rule_id)}{int(start):0{DERIVED_CLAIM_START_WIDTH}d}"


def sk_derived_claim_prefix(rule_id: str) -> str:
    """Every claim of one rule: ``DERIVED#{rule}#``."""
    return f"DERIVED#{rule_id}#"


def sk_derived_rule(rule_id: str) -> str:
    """One row per derivation rule that has cut the source: ``DERIVEDRULE#{rule}``.

    Written (unconditionally, same content) in every mint transaction, so placement can
    list a source's rules with one ``begins_with`` Query and then read each rule's claims
    by time range.
    """
    return f"{sk_derived_rule_prefix()}{rule_id}"


def sk_derived_rule_prefix() -> str:
    return "DERIVEDRULE#"


# ---------------------------------------------------------------------------
# Segment lanes — one partition per (asset, namespace)
# (live-source-read-efficiency; the design notes)
#
#   PK  TENANT#{t}#ASSET#{a}#LANE#{ns}
#   SK  STATE                        the lane's counters (latest, chunk_ms, head_ms, …)
#       C#{c:013d}                   production rows of chunk c (one item; parts C#…#P{i})
#       H#{c:013d}#{n:012d}          chunk c as it was before version n replaced rows in it
#       V#{n:012d}                   a version that edited / replaced / promoted / …
#       VA#{n:012d}                  an append (a window that only added rows in new time)
#       P#{p:012d}#{c:013d}          staged rows of chunk c in pending version p
#       PENDING#{p:012d}             version p is held or open
#       SUM#H#{hour:010d}            per-hour summary (one entry per chunk)
#       SUM#D#{day:008d}             per-day summary (one entry per hour)
#
#   On the ASSET partition:  LANE#{ns}   the lane directory row (a mirror of STATE's facts)
#   Separate partitions:     TENANT#{t}#ASSET#{a}#REPHIST  representation history
#                            TENANT#{t}#ASSET#{a}#EMB      embedded metadata blocks
#
# A lane's items never share a key range with the asset core, so an asset read cannot
# touch them and a busy lane cannot heat the asset's key. Chunk, hour and day indexes are
# zero-padded so a BETWEEN over them is a time range.
# ---------------------------------------------------------------------------

CHUNK_WIDTH = 13  # 10^13 minutes ≈ 19 million years of 60 s chunks on an epoch-ms grid
VERSION_WIDTH = 12
HOUR_WIDTH = 10
DAY_WIDTH = 8


def lane_pk(tenant_id: str, asset_id: str, namespace: str) -> str:
    """The segment lane's own partition: ``{asset pk}#LANE#{ns}``."""
    return f"{asset_pk(tenant_id, asset_id)}#LANE#{namespace}"


def sk_lane_state() -> str:
    return "STATE"


def sk_chunk(chunk: int) -> str:
    """Production rows of one chunk."""
    return f"{sk_chunk_prefix()}{chunk:0{CHUNK_WIDTH}d}"


def sk_chunk_part(chunk: int, part: int) -> str:
    """A continuation part of a chunk whose rows exceed one item: parts ``1..k`` follow
    the base item ``C#{c}`` (the base is part 0)."""
    return f"{sk_chunk(chunk)}#P{part}"


def sk_chunk_parts_prefix(chunk: int) -> str:
    """The prefix every continuation part of ``chunk`` shares (the base item is not one)."""
    return f"{sk_chunk(chunk)}#P"


def part_of_sk(sk: str) -> int:
    """The part number a ``C#`` or ``H#`` sort key names: ``0`` for a base item."""
    head, sep, tail = sk.rpartition("#P")
    return int(tail) if sep and tail.isdigit() else 0


def sk_chunk_prefix() -> str:
    return "C#"


def is_chunk_base_sk(sk: str) -> bool:
    """``C#{c}`` and not a continuation part — what the segment indexer reacts to."""
    return sk.startswith("C#") and "#P" not in sk[2:]


def chunk_of_sk(sk: str) -> int:
    """The chunk index a ``C#``, part or ``H#`` sort key names."""
    return int(sk.split("#")[1])


def sk_history(chunk: int, version: int) -> str:
    """Chunk ``chunk`` as it was before ``version`` replaced or removed rows in it."""
    return f"{sk_history_prefix(chunk)}{version:0{VERSION_WIDTH}d}"


def sk_history_part(chunk: int, version: int, part: int) -> str:
    """Continuation part ``part`` (``1..k``) of the history image ``sk_history``."""
    return f"{sk_history(chunk, version)}#P{part}"


def sk_history_prefix(chunk: int) -> str:
    return f"H#{chunk:0{CHUNK_WIDTH}d}#"


def sk_version(n: int) -> str:
    """A version record: an edit, replace, promote, revert, restore or copy."""
    return f"{sk_version_prefix()}{n:0{VERSION_WIDTH}d}"


def sk_version_prefix() -> str:
    return "V#"


def sk_append(n: int) -> str:
    """An append's record: a window that only added rows in new time."""
    return f"{sk_append_prefix()}{n:0{VERSION_WIDTH}d}"


def sk_append_prefix() -> str:
    return "VA#"


def sk_pending_rows(pending: int, chunk: int) -> str:
    """Staged rows for one chunk of a pending version."""
    return f"{sk_pending_rows_prefix(pending)}{chunk:0{CHUNK_WIDTH}d}"


def sk_pending_rows_part(pending: int, chunk: int, part: int) -> str:
    """Continuation part ``part`` (``1..k``) of a chunk's staged rows."""
    return f"{sk_pending_rows(pending, chunk)}#P{part}"


def sk_pending_rows_prefix(pending: int) -> str:
    return f"P#{pending:0{VERSION_WIDTH}d}#"


def sk_pending(pending: int) -> str:
    """The marker that a version is held or open."""
    return f"{sk_pending_prefix()}{pending:0{VERSION_WIDTH}d}"


def sk_pending_prefix() -> str:
    return "PENDING#"


def sk_sum_hour(hour: int) -> str:
    """The per-hour summary (``hour`` = absolute hour index, ms // 3 600 000)."""
    return f"{sk_sum_hour_prefix()}{hour:0{HOUR_WIDTH}d}"


def sk_sum_hour_prefix() -> str:
    return "SUM#H#"


def sk_sum_day(day: int) -> str:
    """The per-day summary (``day`` = absolute day index, ms // 86 400 000)."""
    return f"{sk_sum_day_prefix()}{day:0{DAY_WIDTH}d}"


def sk_sum_day_prefix() -> str:
    return "SUM#D#"


def sk_lane_directory(namespace: str) -> str:
    """The asset partition's directory row for one lane (the alias map's unit)."""
    return f"{sk_lane_directory_prefix()}{namespace}"


def sk_lane_directory_prefix() -> str:
    return "LANE#"


def rephist_pk(tenant_id: str, asset_id: str) -> str:
    """Representation versions: ``{rep}#{order_key}#{version_id}`` rows, out of REP#."""
    return f"{asset_pk(tenant_id, asset_id)}#REPHIST"


def sk_rephist(rep_id: str, order_key: str, version_id: str) -> str:
    """One representation version, sorted by when its bytes appeared in storage.

    ``order_key`` is ``{objectModifiedAt ISO UTC}#{sequencer}`` for S3 intake (the
    sequencer is a hex token comparable for one key, left-padded to a fixed width) and
    the registration time otherwise, so a ``begins_with`` on ``{rep}#`` returns versions
    in storage order and a late older version sorts into place
    (the design notes). ``version_id`` is the
    version's stable identity; the current version has a row too.
    """
    return f"{sk_rephist_prefix(rep_id)}{order_key}#{version_id}"


def sk_rephist_prefix(rep_id: str) -> str:
    """Every version row of one representation (the trailing ``#`` keeps ``rep-1`` from
    matching ``rep-10``)."""
    return f"{rep_id}#"


def emb_pk(tenant_id: str, asset_id: str) -> str:
    """Embedded metadata blocks: ``{rep}#{version_id}#{std}[#P{part}]`` rows, out of REP#."""
    return f"{asset_pk(tenant_id, asset_id)}#EMB"


def sk_emb_version_prefix(rep_id: str, version_id: str) -> str:
    """Every block (META and parts) extracted for one representation version."""
    return f"{rep_id}#{version_id}#"


def sk_emb_block(rep_id: str, version_id: str, standard: str) -> str:
    """Embedded standards block META row, keyed to (rep, representation version id).

    Extraction-immutable: the write is conditional on absence.
    """
    return f"{sk_emb_version_prefix(rep_id, version_id)}{standard}"


def sk_emb_part_prefix(rep_id: str, version_id: str, standard: str) -> str:
    """The block's ``#P{part}`` rows; parts reassemble by their numeric ``part``
    attribute, never by key order (``P10`` sorts before ``P2``)."""
    return f"{sk_emb_block(rep_id, version_id, standard)}#P"


def sk_emb_part(rep_id: str, version_id: str, standard: str, part: int) -> str:
    """One chunk of a block's field index (Lens-scale blocks exceed one item)."""
    return f"{sk_emb_part_prefix(rep_id, version_id, standard)}{part}"


def lane_identity_from_pk(pk: str) -> tuple[str, str, str] | None:
    """``(tenant, asset, namespace)`` from a lane PK, else ``None``.

    Namespaces are dotted names with no ``#``, so the split is exact.
    """
    parts = pk.split("#")
    if len(parts) != 6 or parts[0] != "TENANT" or parts[2] != "ASSET" or parts[4] != "LANE":
        return None
    return parts[1], parts[3], parts[5]


# ---------------------------------------------------------------------------
# Storage roots — one partition per root, beside the assets.
# ---------------------------------------------------------------------------


def root_pk(tenant_id: str, root_id: str) -> str:
    """A storage root's partition. ``ROOT#`` never collides with ``ASSET#``."""
    return f"TENANT#{tenant_id}#ROOT#{root_id}"


def sk_root() -> str:
    return "ROOT"


# ---------------------------------------------------------------------------
# Asset identifiers — how other systems name an
# asset: its filename, its clip name, the reel or tape it was recorded on, an OMC
# identifier. Two rows per (asset, scope, value):
#
#   TENANT#{t}#IDENTPTR#{scope}#{value} / ASSET#{assetId}   the pointer a lookup reads —
#       one partition per value, one item per asset carrying it (a reel name repeats
#       across shoots), so "which assets are A001C003?" is one Query;
#   TENANT#{t}#ASSET#{assetId} / IDENT#{scope}#{value}      its mirror in the asset's own
#       partition — what a replace diffs against and a purge cleans up from.
#
# ``IDENTPTR`` rather than ``ASSETIDENT``: a key starting ``TENANT#{t}#ASSET`` would share
# the asset partitions' prefix, which stream consumers classify on. ``value`` is the
# NORMALISED value (``domain.asset_identifiers.normalise``); both rows keep it as written.
# ---------------------------------------------------------------------------


def identifier_pointer_pk(tenant_id: str, scope: str, normalised_value: str) -> str:
    return f"TENANT#{tenant_id}#IDENTPTR#{scope}#{normalised_value}"


def sk_identifier_pointer(asset_id: str) -> str:
    return f"ASSET#{asset_id}"


def sk_asset_identifier(scope: str, normalised_value: str) -> str:
    return f"IDENT#{scope}#{normalised_value}"


def sk_asset_identifier_prefix(scope: str | None = None) -> str:
    """Range prefix for an asset's identifier mirrors — every scope, or one."""
    return f"IDENT#{scope}#" if scope else "IDENT#"
