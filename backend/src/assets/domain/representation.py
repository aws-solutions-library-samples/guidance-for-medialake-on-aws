"""Asset representation and location domain models — pure Python, no AWS imports."""

from __future__ import annotations

from enum import StrEnum

from domain.models import StorageClass, StorageStatus
from pydantic import Field

from shared_utilities.models import InternalModel


class RepresentationStructure(StrEnum):
    SINGLE_FILE = "single_file"
    MULTI_TRACK_PACKAGE = "multi_track_package"
    FRAME_SEQUENCE = "frame_sequence"
    SEGMENTED_STREAM = "segmented_stream"
    SPRITE_INDEX = "sprite_index"
    PROJECT = "project"
    #: Several renditions of ONE still image at different resolutions — a
    #: responsive thumbnail ladder. Shipped by image-proxy 1.3.0 (400/800 long-edge
    #: WebP tiers under one representation id) and consumed as an ``img srcset``,
    #: which is why it is a set rather than several representations: the browser
    #: picks the tier, so they must resolve together.
    #:
    #: The value was in the shipped template and the QA notes from the day the
    #: ladder landed, and missing from this enum, so every registration was
    #: rejected with 400 "'image_set' is not a valid RepresentationStructure" —
    #: silently, because the registering client never checked the status.
    IMAGE_SET = "image_set"


class Representation(InternalModel):
    representation_id: str
    asset_id: str
    purposes: set[str] = Field(default_factory=set)
    structure: RepresentationStructure
    technical: dict = Field(default_factory=dict)
    # Total size in bytes of this representation's essence. Set at registration
    # from the intake-supplied object size and re-stamped on every version bump
    # (bytes changed → new size); carried forward unchanged on metadata-only
    # version snapshots and zero-copy promotes.
    size_bytes: int | None = None
    version: int = 1
    derived_from: dict | None = None  # {representation_id, asset_id?}
    produced_by: dict | None = None  # {kind, run_id, ...}
    # Hash of THIS representation's own essence, and the algorithm that produced it.
    # Re-stamped on every version bump, because a version bump is by definition a change of
    # bytes. This is what the create-vs-version decision compares: re-registering an
    # identity-addressed representation with an equal hash is a no-op, an unequal one
    # supersedes. Distinct from ``freshness`` below, which is about the SOURCE rather than
    # this representation — a derivative can be unchanged in itself and still stale because
    # what it was derived from moved on.
    content_hash: str | None = None
    checksum_algorithm: str | None = None
    freshness: dict | None = None  # {source_version, source_content_hash, generated_at}
    effective_storage_class: str | None = None
    status: str = "active"


class Location(InternalModel):
    location_id: str
    component_id: str
    #: The storage root and key the Location was registered by…
    root_id: str = ""
    key: str = ""
    #: The provider's version of the object (an S3 version id), when known.
    object_version_id: str | None = None
    #: … and the provider address derived from the root.
    provider: str = "s3"
    uri: str
    storage_class: StorageClass = StorageClass.STANDARD
    storage_status: StorageStatus = StorageStatus.AVAILABLE
    replica_of: str | None = None
    connector_id: str | None = None
    # Delivery plane selector: "managed" bytes (Derived/Display bucket) are served
    # via CloudFront; "connector" bytes (the source original in a customer bucket)
    # are presigned. Defaults to "connector" for backward compatibility.
    origin: str = "connector"
