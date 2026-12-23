"""Asset Service constants.

Mirrors the detail-types the Asset Service emits that can change an asset's search
document, so CDK can build the ``index_assets`` EventBridge rule as a list instead of
matching every event on ``media-lake.assets``.

Why a list. The rule used to match the whole source, so every ``MediaWindowReady`` (one
per live source per minute) and every segment-grain metadata event re-read and re-indexed
the asset's document, which neither of them can change. CDK cannot import the Lambda layer
or the backend domain, so this is a second copy of the names in
``backend/src/assets/domain/events.py``; ``infra/tests/test_asset_index_rule_mirror.py``
asserts the copy equals that module's detail-types minus the exclusions below, so a new
event is routed to the indexer unless someone proves it cannot change the document.
"""

from __future__ import annotations


class AssetService:
    """Asset Service event vocabulary."""

    EVENT_SOURCE = "media-lake.assets"

    #: How much of a TAMS store Source the connector-creation preview plays (live-source): a live Source's last this-many seconds back from its
    #: live edge, a stopped one whole when it is no longer than this, else its last this
    #: many seconds. Every player-facing segments query of the preview is clipped to it.
    #: Bounds 300 to 14,400, checked by ``infra/tests/test_tams_preview_window.py``.
    TAMS_PREVIEW_WINDOW_SECONDS = 3600

    #: Detail-types the Asset Service emits that the indexer must NOT receive. Each is
    #: here with the reason the document cannot change; the mirror test treats every
    #: other detail-type in ``domain/events.py`` as indexable.
    INDEX_EXCLUDED_DETAIL_TYPES: tuple[str, ...] = (
        # One per window per live source; the window is a range on a timeline the
        # document does not carry (the head is not projected). The timeline's
        # open/complete state arrives as AssetMediaTimelineChanged.
        "MediaWindowReady",
        # A field cleared on segment rows; segment documents are rebuilt by the
        # segment indexer from the table stream, and the asset document carries no
        # segment payload.
        "SegmentsRedacted",
        # Download jobs (main's asset downloads): a job's state, owned by the
        # download-jobs table and the owner's notification; nothing on the asset
        # document changes when a download is restored, ready or failed.
        "DownloadFailed",
        "DownloadReady",
        "DownloadRestoreStarted",
        # Storage tiering and archive retrieval (main's tiering): the state of a
        # placement or retrieval request, owned by the request row. The location
        # change that moves an object's class also emits EffectiveStorageClassChanged,
        # which is routed and rebuilds ``storage_tier``.
        "ArchiveRetrievalCompleted",
        "ArchiveRetrievalExpired",
        "ArchiveRetrievalStarted",
        "StorageTierBulkCompleted",
        "StorageTierChanged",
        "StorageTierRequestFailed",
        "StorageTierRequested",
        # A representation version's history row removed or marked unrestorable; the
        # document carries no version history.
        "RepresentationVersionPruned",
        # The tenant erasure worker's acknowledgement to Audit; the tenant's documents
        # are erased by the Indexes domain, so nothing is left to rebuild.
        "TenantDataErased",
    )

    #: The ``index_assets`` rule's ``detail-type`` list. Kept sorted; the mirror test
    #: compares it as a set against the domain's events.
    INDEX_DETAIL_TYPES: tuple[str, ...] = (
        "AssetAdopted",
        "AssetCreated",
        "AssetEditionCreated",
        "AssetFileDeleteMarkerCreated",
        # The document carries ``hold_count`` (index_assets/logic.py).
        "AssetHoldPlaced",
        "AssetHoldReleased",
        "AssetMediaTimelineChanged",
        "AssetMetadataUpdated",
        "AssetMovedToTrash",
        "AssetOrphaned",
        "AssetPermanentlyDeleted",
        "AssetReclassified",
        "AssetRelationshipAdded",
        "AssetRelationshipRemoved",
        "AssetRestoredFromTrash",
        "AssetSchemaApplied",
        "AssetSourceRenditionsChanged",
        "AssetStatusChanged",
        "AssetThumbnailCropChanged",
        "AssetUpdated",
        "ComponentLocationAdded",
        "ComponentRemoved",
        "DerivativeReviewRequired",
        "DuplicateReviewRequired",
        "DuplicateReviewResolved",
        "EffectiveStorageClassChanged",
        "EmbeddingSetReady",
        "MetadataAliasUpdated",
        "ObjectIngested",
        "RepresentationReaffirmed",
        "RepresentationReclassified",
        "RepresentationRegistered",
        # The document is rebuilt from the tree, so the removed representation drops out.
        "RepresentationRemoved",
        "RepresentationSuperseded",
    )
