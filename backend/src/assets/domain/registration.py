"""The deterministic registration decision rule.

Keyed on the canonical storage_uri (via GSI1 LOC#) + content hash (GSI1 HASH#)
+ producer object tags. Pure function — no I/O.

Grouping is **advisory only**: a `groupKey` never causes the connector or the
asset service to withhold or auto-merge assets. Every first-seen object becomes
its own standalone Asset; the `groupKey` is recorded as a hint a later validation
/ merge step (a pipeline node, or a human) can use to decide whether to combine
them. There is no `GROUPING_CANDIDATE` withhold.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Decision(StrEnum):
    NEW_ASSET = "new_asset"
    NO_OP = "no_op"
    NEW_VERSION = "new_version"
    #: A newly landed object that CLAIMS to be the next version of a named
    #: representation. Distinct from ``NEW_VERSION``, which is the same
    #: ``storage_uri`` re-ingested with changed bytes: there the prior location is
    #: known and its LOCPTR is repointed, here the bytes are at a new uri and the
    #: representation has to be pointed at them.
    VERSION_OF = "version_of"
    RECONCILE = "reconcile"
    DERIVATIVE = "derivative"
    #: The completion registration of an object whose Location was minted from the
    #: first part of its in-progress multipart upload (``receiving``). The Location
    #: becomes ``available`` and takes the completed object's size and hash — it is
    #: the same bytes finally landing, not a second version of them.
    UPLOAD_FINALIZED = "upload_finalized"
    #: The same bytes seen again at a known uri, as a new S3 object version or a
    #: re-upload to an unversioned bucket. No new representation version: the
    #: location is pointed at the newest S3 version and the last-seen fields move
    #: Starts no pipeline.
    TOUCHED = "touched"
    #: A known uri, registered as its own asset, now CLAIMS to be the next version of a
    #: different asset (the version-of link appeared after registration, e.g. an S3
    #: annotation written after upload). The standalone asset moves into the target
    #: and is deleted.
    LINK_AS_VERSION = "link_as_version"
    #: A new S3 version (or an unversioned overwrite) arrived without a CRC64NVME, at
    #: the same size as the bytes it replaces, and nothing cheaper tells whether its
    #: bytes changed. Nothing is written: the intake adapter computes the checksum and
    #: registers the event again with it, and only that registration decides (and
    #: starts pipelines);
    #: hashless versions.
    HASH_PENDING = "hash_pending"
    #: An object version for a known key that arrived after a newer one was applied
    #: (S3 events are unordered). Recorded as a history version in storage order, never
    #: current, no pipelines.
    LATE_VERSION = "late_version"


#: Most S3 version ids a location remembers. Enough to recognise a redelivery, a
#: restore or a late event for any version the retention limit keeps.
KNOWN_OBJECT_VERSIONS_CAP = 100


def known_object_version_ids(location: dict | None) -> set[str]:
    """Every S3 version id ``location`` has registered (its current one included)."""
    if not location:
        return set()
    known = {str(v) for v in (location.get("known_object_version_ids") or []) if v}
    if location.get("object_version_id"):
        known.add(str(location["object_version_id"]))
    return known


def sequencer_is_older(incoming: str | None, stored: str | None) -> bool:
    """Whether S3 sequencer ``incoming`` orders before ``stored`` for the same key.

    S3 sequencers are hexadecimal strings comparable only between events for one key;
    a longer value is not necessarily larger, so both are left-padded before the
    comparison (per the S3 event notification documentation). Missing values never
    count as older: without both tokens there is no order to enforce.
    """
    if not incoming or not stored:
        return False
    width = max(len(incoming), len(stored))
    return incoming.upper().rjust(width, "0") < stored.upper().rjust(width, "0")


#: S3 checksum types. A FULL_OBJECT checksum covers the bytes, so two of the same
#: algorithm differ exactly when the bytes do. A COMPOSITE one is a checksum of the
#: part checksums: equal values mean the same bytes, but identical bytes uploaded with
#: another part layout give another value, so a mismatch proves nothing.
FULL_OBJECT = "FULL_OBJECT"
COMPOSITE = "COMPOSITE"


def _clean_etag(value: object) -> str:
    return str(value or "").strip().strip('"')


def same_bytes_signal(
    location: dict,
    *,
    incoming_e_tag: str | None,
    incoming_native_checksums: list[dict] | None,
) -> bool | None:
    """Whether the S3 metadata alone shows the bytes are unchanged.

    ``True`` when the ETag or a native checksum of the same algorithm and type matches
    the one stored for ``location``; ``False`` when a FULL_OBJECT checksum of the same
    algorithm differs; ``None`` when nothing comparable is present. An equal ETag means
    the same object bytes whatever produced it (MD5, multipart or SSE-KMS); a differing
    ETag proves nothing, because the same bytes uploaded another way get another one.
    """
    prior_etag = _clean_etag(location.get("e_tag"))
    if prior_etag and _clean_etag(incoming_e_tag) == prior_etag:
        return True
    prior = {
        (str(c.get("algorithm") or "").upper(), str(c.get("type") or FULL_OBJECT).upper()): c.get(
            "value"
        )
        for c in location.get("native_checksums") or []
        if isinstance(c, dict) and c.get("value")
    }
    verdict: bool | None = None
    for c in incoming_native_checksums or []:
        algorithm = str(c.get("algorithm") or "").upper()
        kind = str(c.get("type") or FULL_OBJECT).upper()
        stored = prior.get((algorithm, kind))
        if not stored or not c.get("value"):
            continue
        if stored == c["value"]:
            return True
        if kind == FULL_OBJECT:
            verdict = False
    return verdict


@dataclass
class DecisionResult:
    decision: Decision
    context: dict = field(default_factory=dict)


def _asset_id_of(hit: dict) -> str:
    """Extract the assetId from a hit row's PK (``TENANT#{t}#ASSET#{assetId}``)."""
    pk = hit.get("PK", "")
    return pk.split("#ASSET#", 1)[1] if "#ASSET#" in pk else pk


def select_canonical(hits: list[dict], incoming_connector_id: str | None) -> tuple[dict, str]:
    """Server-authoritative, deterministic canonical selection + dedup scope.

    Given the ``by-checksum`` hits (Component rows carrying ``connector_id``) and the
    incoming registration's connector, choose the canonical Asset the new object dedups
    against and classify the scope:

    - Prefer a **same-connector** match (scope ``same_connector``); the canonical is the
      lowest/oldest ``assetId`` among the same-connector hits.
    - Otherwise every hit is cross-connector (scope ``cross_connector``); the canonical is
      the lowest/oldest ``assetId`` overall.

    ``assetId`` is a time-ordered sortable id, so "lowest" == "oldest". Selection is
    independent of the (eventually-consistent) GSI read order — the same inputs always
    yield the same canonical, satisfying the determinism rule.
    """
    same_connector = [
        h
        for h in hits
        if incoming_connector_id is not None and h.get("connector_id") == incoming_connector_id
    ]
    if same_connector:
        return min(same_connector, key=_asset_id_of), "same_connector"
    return min(hits, key=_asset_id_of), "cross_connector"


#: All dedup strategies valid for the same-connector scope.
DEDUP_STRATEGIES = frozenset(
    {"merge", "link_auto_accept", "link_and_review", "independent_copy", "prevent"}
)
#: The default applied when a strategy is absent or unrecognized.
DEFAULT_DEDUP_STRATEGY = "link_and_review"


def resolve_dedup_strategy(
    scope: str,
    *,
    same_connector: str | None = None,
    cross_connector: str | None = None,
    single: str | None = None,
) -> str:
    """Resolve the effective, server-authoritative dedup strategy for a scope.

    Precedence: the scope-specific two-scope value (``same_connector`` for a same-connector
    match, ``cross_connector`` for a cross-connector match), else the legacy single
    ``dedup_strategy``. An absent or unrecognized value resolves to ``link_and_review``.

    Guardrail (defense-in-depth): a ``merge`` requested for the **cross-connector** scope is
    **always** downgraded to ``link_and_review`` — cross-connector merges are never possible.
    """
    chosen = (same_connector if scope == "same_connector" else cross_connector) or single
    if chosen not in DEDUP_STRATEGIES:
        chosen = DEFAULT_DEDUP_STRATEGY
    if scope == "cross_connector" and chosen == "merge":
        chosen = DEFAULT_DEDUP_STRATEGY
    return chosen


def registration_decision(
    *,
    location_hit: dict | None,
    hash_hits: list[dict],  # noqa: ARG001 — reserved for hash-collision decisioning (tests/API stability)
    object_tags: dict,
    grouping: str = "standalone",  # noqa: ARG001 — advisory only; never withholds/auto-merges
    incoming_hash: str | None = None,
    incoming_size: int | None = None,
    prior_size: int | None = None,
    incoming_object_version_id: str | None = None,
    incoming_sequencer: str | None = None,
    bucket_versioned: bool | None = None,
    incoming_e_tag: str | None = None,
    incoming_native_checksums: list[dict] | None = None,
    version_of: dict | None = None,
    checksum_unavailable: bool = False,
    incoming_in_progress: bool = False,
) -> DecisionResult:
    """Decide what a registration does. Pure: every input is passed in.

    ``version_of`` (``{asset_id, representation_id}``) is the explicit link the object
    carries: the ``medialake.version-of`` annotation or a writer's declared intent.
    Object tags no longer carry a version link.

    ``incoming_e_tag`` / ``incoming_native_checksums`` are the object's S3 ETag and the
    non-CRC64NVME checksums S3 holds for it; with no CRC64NVME they can still show the
    bytes unchanged (:func:`same_bytes_signal`). When nothing decides, a hashless
    version is ``HASH_PENDING``: the adapter computes the hash and comes back. With
    ``checksum_unavailable`` (no hash can be computed) it is decided without one: a
    versioned overwrite is a new version, an unversioned one a no-op.

    ``incoming_object_version_id`` / ``incoming_sequencer`` describe the S3 object version
    and event being registered; ``bucket_versioned`` defaults to "a version id was
    sent". For a known uri (rule 4) the outcome follows the registration rules
    below, and ``NEW_VERSION`` carries
    ``prior_restorable``: whether the bytes of the version it supersedes can still be
    fetched (only with an S3 version id).
    """
    if bucket_versioned is None:
        bucket_versioned = incoming_object_version_id is not None
    rep_id_claim = object_tags.get("medialake-representation-id")
    derived_from = object_tags.get("medialake-derived-from")
    asset_id_claim = object_tags.get("medialake-asset-id")
    purpose = object_tags.get("medialake-representation-purpose")
    link_asset = (version_of or {}).get("asset_id")
    link_rep = (version_of or {}).get("representation_id")

    # U. Multipart-upload intake (S3 GetPart). Checked first because both cases are
    #    about a Location whose bytes are not all there, which no later rule models.
    #
    #    - An in-progress registration of a uri that is already known never changes
    #      it: either it is the same upload announced again (the Location is
    #      ``receiving``) or a new upload is overwriting an object that exists (the
    #      Location is ``available``, and the existing bytes stay authoritative until
    #      the new upload completes — at which point rule 4 versions it as usual).
    #    - A completion registration of a ``receiving`` Location finalizes it. Rule 4
    #      would otherwise compare the completed size with the empty part-time size
    #      and call the arrival of the bytes a new version of themselves.
    if location_hit is not None and incoming_in_progress:
        return DecisionResult(Decision.NO_OP, {"location": location_hit})
    if location_hit is not None and location_hit.get("storage_status") == "receiving":
        return DecisionResult(Decision.UPLOAD_FINALIZED, {"location": location_hit})

    # 0. Claimed new VERSION of an existing Representation ("{assetId}/{repId}").
    #
    #    Checked first because it is the most specific claim: it names both the asset
    #    and the representation AND says what to do with them. Rule 1 would otherwise
    #    swallow it — a version claim carries a representation id, and attaching a
    #    second Location to the same component is not a version bump. The distinction
    #    matters: an attached Location says "the same content also lives here", and a
    #    version says "this is the content now, and here is what it was".
    #
    #    Only for a NEW storage_uri. When the uri is already known, rule 4's
    #    NEW_VERSION already handles changed bytes and is the better answer — it holds
    #    the LOCPTR that has to be repointed.
    if link_asset and location_hit is not None and link_asset != _asset_id_of(location_hit):
        return DecisionResult(
            Decision.LINK_AS_VERSION,
            {
                "location": location_hit,
                "asset_id": link_asset,
                "representation_id": link_rep or None,
            },
        )
    if link_asset and location_hit is None:
        return DecisionResult(
            Decision.VERSION_OF,
            {
                "asset_id": link_asset,
                # Absent rather than empty when unparseable, so the caller refuses the
                # registration instead of superseding a representation it guessed at.
                "representation_id": link_rep or rep_id_claim or None,
                "purpose": purpose,
            },
        )

    # 1. Claimed pre-registered Representation (most specific) → reconcile: attach the landed Location.
    if rep_id_claim and location_hit is None:
        return DecisionResult(
            Decision.RECONCILE,
            {"asset_id": asset_id_claim, "representation_id": rep_id_claim, "purpose": purpose},
        )

    # 2. Derivative tag → new Representation DERIVED_FROM (checked BEFORE asset-id-alone).
    #    Target asset = explicit asset-id tag, else the assetId embedded in derived_from ("{assetId}/{repId}").
    if derived_from and location_hit is None:
        target_asset = asset_id_claim or (
            derived_from.split("/", 1)[0] if "/" in derived_from else None
        )
        return DecisionResult(
            Decision.DERIVATIVE,
            {"asset_id": target_asset, "derived_from": derived_from, "purpose": purpose},
        )

    # 3. Asset-id alone (no rep-id, no derived-from) → additive new Representation on that asset.
    if asset_id_claim and location_hit is None:
        return DecisionResult(
            Decision.RECONCILE, {"asset_id": asset_id_claim, "additive": True, "purpose": purpose}
        )

    # 4. Known storage_uri.
    if location_hit is not None:
        return _known_uri_decision(
            location_hit,
            incoming_hash=incoming_hash,
            incoming_size=incoming_size,
            prior_size=prior_size,
            incoming_object_version_id=incoming_object_version_id,
            incoming_sequencer=incoming_sequencer,
            bucket_versioned=bucket_versioned,
            incoming_e_tag=incoming_e_tag,
            incoming_native_checksums=incoming_native_checksums,
            checksum_unavailable=checksum_unavailable,
        )

    # 5. Otherwise a brand-new standalone asset. Any grouping (package member/root,
    #    sequence, stream, companion) still mints its own asset; the advisory groupKey
    #    is recorded for later validation/merge — never auto-merged here.
    return DecisionResult(Decision.NEW_ASSET, {})


def _known_uri_decision(
    location_hit: dict,
    *,
    incoming_hash: str | None,
    incoming_size: int | None,
    prior_size: int | None,
    incoming_object_version_id: str | None,
    incoming_sequencer: str | None,
    bucket_versioned: bool,
    incoming_e_tag: str | None = None,
    incoming_native_checksums: list[dict] | None = None,
    checksum_unavailable: bool = False,
) -> DecisionResult:
    """Rule 4: a registration for a uri the catalog already holds."""
    ctx = {"location": location_hit}
    prior = location_hit.get("content_hash")
    size_changed = (
        incoming_size is not None and prior_size is not None and incoming_size != prior_size
    )
    signal = same_bytes_signal(
        location_hit,
        incoming_e_tag=incoming_e_tag,
        incoming_native_checksums=incoming_native_checksums,
    )

    if bucket_versioned and incoming_object_version_id:
        # A version this location already registered: a redelivery, a replay, or an
        # event for a version a restore brought back. Nothing changes, but a hash the
        # location lacked is still worth attaching.
        if incoming_object_version_id in known_object_version_ids(location_hit):
            current_object = location_hit.get("object_version_id")
            return DecisionResult(
                Decision.NO_OP,
                {
                    **ctx,
                    "attach_hash": incoming_hash is not None
                    and prior is None
                    and incoming_object_version_id == current_object,
                    # A hash for a known non-current object version attaches to that
                    # version's row (a history import's checksum).
                    "attach_history_hash": incoming_hash is not None
                    and incoming_object_version_id != current_object,
                },
            )
        # An event older than the one already applied for this key (S3 events arrive
        # unordered on every path, EventsV2 included): a version the catalog has not
        # seen, recorded in storage order behind the newer ones, never current.
        if sequencer_is_older(incoming_sequencer, location_hit.get("last_sequencer")):
            return DecisionResult(Decision.LATE_VERSION, ctx)
        if incoming_hash is not None and prior is not None:
            if incoming_hash == prior:
                return DecisionResult(Decision.TOUCHED, ctx)
            return DecisionResult(Decision.NEW_VERSION, {**ctx, "prior_restorable": True})
        changed = {**ctx, "prior_restorable": True}
        if incoming_hash is None:
            # No CRC64NVME. A different size, or a full-object checksum that differs, is
            # changed bytes; an equal ETag or checksum is the same bytes.
            if size_changed or signal is False:
                return DecisionResult(Decision.NEW_VERSION, changed)
            if signal is True:
                return DecisionResult(Decision.TOUCHED, ctx)
            # Undecidable without reading the bytes. The adapter computes the
            # CRC64NVME (and the replaced version's, when it has none) and comes
            # back, so a same-bytes re-upload starts no pipeline. When it cannot,
            # the version is kept as new rather than lost.
            if checksum_unavailable:
                return DecisionResult(Decision.NEW_VERSION, changed)
            return DecisionResult(
                Decision.HASH_PENDING,
                {
                    **ctx,
                    "prior_object_version_id": location_hit.get("object_version_id"),
                    "prior_hashed": prior is not None,
                },
            )
        # The location was registered hashless: compare sizes and S3 metadata.
        if size_changed or signal is False:
            return DecisionResult(Decision.NEW_VERSION, changed)
        return DecisionResult(Decision.TOUCHED, {**ctx, "attach_hash": True})

    # Unversioned (or no version id sent): an overwrite destroys the prior bytes, so
    # a superseded version is history without content.
    unversioned = {**ctx, "prior_restorable": False}
    if incoming_hash is not None and prior is not None:
        if incoming_hash != prior:
            return DecisionResult(Decision.NEW_VERSION, unversioned)
        return DecisionResult(Decision.TOUCHED, ctx)
    if incoming_hash is not None and prior is None:
        # 4a. The location was registered WITHOUT a hash — no native checksum was
        #     readable and the deferred compute had not landed — so there is nothing
        #     to compare. Treating that as unchanged is what kept an overwritten
        #     object's old bytes in the catalog forever (every later re-ingest was a
        #     no_op, hash or not). A different size is changed bytes for certain, so
        #     that is a new version. Otherwise the incoming hash describes the bytes
        #     already registered and is attached (a known uri with a newly
        #     supplied hash is a no-op-or-update, never a duplicate).
        if size_changed or signal is False:
            return DecisionResult(Decision.NEW_VERSION, unversioned)
        return DecisionResult(Decision.NO_OP, {**ctx, "attach_hash": True})
    # No CRC64NVME on an unversioned overwrite (or a re-ingest of the same object).
    if size_changed or signal is False:
        return DecisionResult(Decision.NEW_VERSION, unversioned)
    if signal is None and prior is not None and not checksum_unavailable:
        # The stored hash is of the bytes the overwrite replaced, so the computed one
        # decides. Without a stored hash there is nothing to compare: those bytes are
        # gone, and the registration stays a no_op.
        return DecisionResult(
            Decision.HASH_PENDING, {**ctx, "prior_object_version_id": None, "prior_hashed": True}
        )
    return DecisionResult(Decision.NO_OP, ctx)


def location_version_fields(
    location: dict | None,
    *,
    object_version_id: str | None,
    sequencer: str | None,
    e_tag: str | None = None,
    native_checksums: list[dict] | None = None,
) -> dict:
    """The S3 version fields a Location write carries for this registration.

    Empty when the registration names no S3 version, no sequencer and no S3 metadata
    (non-S3 intake, an unversioned bucket without ordering), so such writes are
    unchanged. ``e_tag`` and ``native_checksums`` describe the bytes now current and are
    what the next hashless registration is compared against (:func:`same_bytes_signal`).
    """
    fields: dict = {}
    if e_tag:
        fields["e_tag"] = _clean_etag(e_tag)
    if native_checksums is not None:
        fields["native_checksums"] = [
            {
                "algorithm": str(c.get("algorithm") or "").upper(),
                "type": str(c.get("type") or FULL_OBJECT).upper(),
                "value": str(c["value"]),
            }
            for c in native_checksums
            if isinstance(c, dict) and c.get("value") and c.get("algorithm")
        ]
    if object_version_id:
        known = [v for v in (location or {}).get("known_object_version_ids") or [] if v]
        prior = (location or {}).get("object_version_id")
        if prior and prior not in known:
            known.append(prior)
        if object_version_id not in known:
            known.append(object_version_id)
        fields["object_version_id"] = object_version_id
        fields["known_object_version_ids"] = known[-KNOWN_OBJECT_VERSIONS_CAP:]
        # S3 keeps a restored copy per OBJECT VERSION. When the Location moves to a new
        # version (a copy onto itself, the usual way to change metadata, or new bytes),
        # the restore state recorded for the old version no longer describes anything:
        # the new version is readable or archived by its own storage class. Left in
        # place, a GLACIER copy of a retrieved object read as Retrieved and resolve
        # signed URLs S3 refused (found live on a test deployment).
        location_status = str((location or {}).get("storage_status") or "")
        if prior and object_version_id != prior and location_status.startswith("restore_"):
            # Resetting the status is enough: every reader consults ``restore_expiry``
            # only under ``restore_completed`` (domain.storage_tier.classify_location,
            # the Files rail's locationStorageTier), so the old expiry is inert.
            fields["storage_status"] = "available"
    if sequencer and not sequencer_is_older(sequencer, (location or {}).get("last_sequencer")):
        fields["last_sequencer"] = sequencer
    return fields
