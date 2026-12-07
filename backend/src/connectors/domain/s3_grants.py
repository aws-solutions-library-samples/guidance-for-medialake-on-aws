"""The S3 reads every connector Worker role grants on its bucket.

One list for the connector Worker role (``api/provisioner.py``), whether the role is
created in this account or, for a cross-account connector, through the customer's
provisioning role (``ConnectorProvisioner.for_satellite``): one provisioner, one Worker.

Version reads:

* ``GetObjectVersion`` / ``GetObjectVersionTagging`` / ``GetObjectVersionAttributes``:
  every ingest read is pinned to the event's ``VersionId``, and S3 authorises a
  versioned read on the ``*Version*`` action, not on ``GetObject``.
* ``ListObjectAnnotations`` / ``GetObjectAnnotation`` and their ``*Version*`` forms:
  the ``medialake.version-of`` annotation that links a new object as the next version
  of an asset. The Worker reads it on the event's ``VersionId``, which S3
  authorises on ``GetObjectVersionAnnotation``.
* ``ListBucketVersions``: history import on sync and reading which version is
  current after a version is removed.
* ``GetBucketVersioning`` / ``GetLifecycleConfiguration``: the ``match_s3`` retention
  mode reads whether the bucket keeps versions and how many.
"""

from __future__ import annotations

#: Object-scope reads (``arn:aws:s3:::{bucket}/*``).
OBJECT_READ_ACTIONS: tuple[str, ...] = (
    "s3:GetObject",
    "s3:HeadObject",
    "s3:GetObjectTagging",
    # GetObjectAttributes is the checksum-acquisition call: without it the
    # Worker degrades to hashless ingest on EVERY object (dedup deferred to async
    # compute) — CRC64NVME is never read natively.
    "s3:GetObjectAttributes",
    "s3:GetObjectVersion",
    "s3:GetObjectVersionTagging",
    "s3:GetObjectVersionAttributes",
    "s3:ListObjectAnnotations",
    "s3:GetObjectAnnotation",
    # A read that names a VersionId is authorized against the version actions, and the
    # Worker always reads the version its event names.
    "s3:ListObjectVersionAnnotations",
    "s3:GetObjectVersionAnnotation",
)

#: Retrieval of offline bytes (``arn:aws:s3:::{bucket}/{prefix}/*``), every connector.
#: ``RestoreObject`` writes no bytes (S3 owns the temporary readable copy), so a
#: ``read_only`` connector may retrieve too.
OBJECT_RETRIEVE_ACTIONS: tuple[str, ...] = ("s3:RestoreObject",)

#: Bucket-scope reads (``arn:aws:s3:::{bucket}``).
BUCKET_READ_ACTIONS: tuple[str, ...] = (
    # ListBucket is required for HeadObject to return an honest 404/405 — without it
    # S3 masks not-found as 403, so the visibility reconciliation (delete-marker
    # restore) cannot distinguish "object gone" from "object visible".
    "s3:ListBucket",
    "s3:GetBucketLocation",
    "s3:ListBucketVersions",
    "s3:GetBucketVersioning",
    "s3:GetLifecycleConfiguration",
)
