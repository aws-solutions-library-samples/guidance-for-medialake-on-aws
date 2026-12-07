"""Rekognition adapter for the Entity Service's face surface.

The Entity Service holds the **only** ``IndexFaces`` grant on a tenant collection in
the deployment. No pipeline role has it, which is the boundary that makes "a
vector is stored only because an identity was named" a property of IAM rather than of
code discipline. This module is the whole of that privilege, kept in one file so the
grant has one call site.

Three behaviours here are not conveniences:

**Collection creation is idempotent.** ``ResourceAlreadyExistsException`` is success.
The registry's conditional claim already makes one caller the creator, but a
retry of that caller — or a collection left behind by a rolled-back registry write —
must converge rather than fail an attachment.

**``IndexFaces`` is asked for exactly one face — and only for a crop already checked to
hold one.** ``MaxFaces=1`` with ``QualityFilter="NONE"``. The crop is already a
single-face crop cut with fixed padding from the track's bounding box, so more
than one face in it means the crop is wrong and indexing the largest silently stores the
wrong person's vector under this identity. :meth:`RekognitionClient.check_crop` runs
``DetectFaces`` FIRST, because ``IndexFaces`` has already STORED the vector by the time its
response shows a second face — and this role cannot delete one. Checking afterwards
refused the crop in words while leaving the ambiguous vector in the collection, labelled
with the identity, where every later search could match it. ``QualityFilter`` is ``NONE``
deliberately: Rekognition's own quality filter applies absolute thresholds, and the design
records the measurement that made absolute quality gates a fairness liability — on a
two-hour broadcast a sharpness floor rejected 86.8% of faces and a brightness ceiling
rejected "98–100% of the LIGHTEST-lit people's faces while passing 89% of a dark-skinned
anchor's". Quality ranking is relative, upstream, in ``face-track``.

**A zero-face index is an error, not an empty success.** If Rekognition finds no face
in a crop the caller must know: silently returning no face id would leave a named
identity with no vector and nothing to say why, and the next run would mint a
duplicate because there was nothing to match against.

"""

from __future__ import annotations

import os
from typing import Any

import boto3
from botocore.exceptions import ClientError

__all__ = [
    "CropUnavailableError",
    "FaceIndexResult",
    "NoFaceInCropError",
    "RekognitionClient",
    "TooManyFacesInCropError",
]

#: Fraction of the primary face's area at which a second face in the crop makes the
#: crop unusable (the node's ``CROP_SECONDARY_FACE_AREA_RATIO``). Mirrored here because
#: this is the last point that can refuse the crop; the node applies it first when
#: choosing which frame to cut, and this is the check that the node actually did.
CROP_SECONDARY_FACE_AREA_RATIO = 0.3

_client: Any = None


def _rekognition() -> Any:
    global _client
    if _client is None:
        _client = boto3.client("rekognition")
    return _client


class NoFaceInCropError(RuntimeError):
    """``IndexFaces`` found no face in the supplied crop.

    Surfaced rather than absorbed: an identity named with no stored vector cannot be
    matched by a later run, so the next run mints a duplicate — and nothing in the
    data would record why.
    """


class CropUnavailableError(RuntimeError):
    """Rekognition could not read the crop (``InvalidS3ObjectException``).

    A registry crop is replaced when its contribution is re-indexed, so a key read from an
    older row (a recent mint's crop, a contribution's reference) can name a deleted object.
    Raised by the registry reads so a caller treats that one comparison as unavailable
    instead of failing the whole resolve (found on a test deployment: every hour's final resolve
    answered 500).
    """


def _missing_crop(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "InvalidS3ObjectException"


class TooManyFacesInCropError(RuntimeError):
    """The crop contains a second face large enough to be ambiguous.

    ``SearchFacesByImage`` and ``IndexFaces`` both act on the LARGEST face in the
    image, so a crop with two comparable faces indexes whichever happened to be
    bigger — storing one person's vector against another person's identity.

    ``stray_face_id`` is set only when the ambiguity was discovered AFTER ``IndexFaces``
    stored a vector (the backstop in :meth:`RekognitionClient.index_face`): that vector
    exists, carries the identity's ``ExternalImageId``, and this role cannot delete it —
    so the caller must record it for whoever can.
    """

    def __init__(self, message: str, *, stray_face_id: str = "") -> None:
        super().__init__(message)
        self.stray_face_id = stray_face_id


class FaceIndexResult:
    """What was stored, and under which model.

    ``face_model_version`` rides along because a similarity score is meaningless
    without the model that produced it, and the model is pinned per collection
    — so it is recorded on the face row rather than looked up later.
    """

    __slots__ = ("bounding_box", "face_id", "face_model_version", "image_id")

    def __init__(
        self,
        *,
        face_id: str,
        face_model_version: str,
        bounding_box: dict[str, Any],
        image_id: str = "",
    ) -> None:
        self.face_id = face_id
        self.face_model_version = face_model_version
        self.bounding_box = bounding_box
        self.image_id = image_id


class RekognitionClient:
    """Collection provisioning and single-face indexing for the Entity Service."""

    def __init__(self, client: Any = None) -> None:
        self._client = client

    @property
    def client(self) -> Any:
        return self._client if self._client is not None else _rekognition()

    def create_collection(self, collection_id: str) -> dict[str, Any]:
        """Create the collection, treating "already exists" as success.

        Returns:
            ``{"face_model_version": str, "arn": str}``. On the already-exists path
            the values come from ``DescribeCollection``, because the registry row
            pins the model version and a row without one cannot be reconciled.
        """
        try:
            response = self.client.create_collection(CollectionId=collection_id)
            return {
                "face_model_version": str(response.get("FaceModelVersion") or ""),
                "arn": str(response.get("CollectionArn") or ""),
            }
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ResourceAlreadyExistsException":
                raise
        return self.describe_collection(collection_id)

    def describe_collection(self, collection_id: str) -> dict[str, Any]:
        """Read the pinned model version, ARN and face count."""
        response = self.client.describe_collection(CollectionId=collection_id)
        return {
            "face_model_version": str(response.get("FaceModelVersion") or ""),
            "arn": str(response.get("CollectionARN") or response.get("CollectionArn") or ""),
            "face_count": int(response.get("FaceCount") or 0),
        }

    def delete_collection(self, collection_id: str) -> bool:
        """Delete a collection; a missing one is success. Returns whether it existed.

        Used for entities-owned transient collections only (person-faces); the API
        role holds ``DeleteCollection`` on the ``…-ft-*`` pattern and nothing else.
        """
        try:
            self.client.delete_collection(CollectionId=collection_id)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                return False
            raise
        return True

    def search_face(
        self,
        collection_id: str,
        *,
        bucket: str,
        key: str,
        max_candidates: int,
        min_similarity: float,
    ) -> list[dict[str, Any]]:
        """``SearchFacesByImage`` — who, among the stored vectors, is this probe.

        Returns ``[{entity_id, face_id, similarity}]``, best first. ``entity_id``
        comes from the ``ExternalImageId`` the attach route stamps on every
        indexed face — which is what makes a collection match resolvable
        to an identity without a table read per candidate. A face indexed
        without one (drift the sweeper reconciles) yields an empty ``entity_id``
        and is FILTERED OUT rather than surfaced: a similarity score against
        nobody is not an identification.

        The probe acts on the LARGEST face in the image (the API's own rule);
        a probe with no detectable face raises :class:`NoFaceInCropError`, the
        same refusal the index path uses, because "no candidates" and "no face
        in your image" must not be conflatable.
        """
        try:
            response = self.client.search_faces_by_image(
                CollectionId=collection_id,
                Image={"S3Object": {"Bucket": bucket, "Name": key}},
                MaxFaces=max_candidates,
                FaceMatchThreshold=min_similarity,
                QualityFilter="NONE",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            message = str(exc.response.get("Error", {}).get("Message") or "")
            if code == "InvalidParameterException" and "no faces" in message.lower():
                raise NoFaceInCropError(
                    f"Rekognition found no face in s3://{bucket}/{key}"
                ) from exc
            raise
        candidates: list[dict[str, Any]] = []
        model_version = str(response.get("FaceModelVersion") or "")
        for match in response.get("FaceMatches") or []:
            face = match.get("Face") or {}
            entity_id = str(face.get("ExternalImageId") or "")
            if not entity_id:
                continue
            candidates.append(
                {
                    "entity_id": entity_id,
                    "face_id": str(face.get("FaceId") or ""),
                    "similarity": float(match.get("Similarity") or 0.0),
                    # Which index and which model produced this number: a similarity
                    # is meaningless without both, and identify now fans out
                    # across every index the tenant owns.
                    "collection_id": collection_id,
                    "face_model_version": model_version,
                }
            )
        candidates.sort(key=lambda c: -c["similarity"])
        return candidates

    def check_crop(self, *, bucket: str, key: str) -> None:
        """Refuse a crop with no face, or with a second face comparable to the first.

        ``DetectFaces`` stores nothing, which is the whole reason this runs before
        ``IndexFaces``: once ``IndexFaces`` has answered, the vector exists and the API
        role cannot delete it. It also protects a probe — ``SearchFacesByImage``
        acts on the largest face, so an ambiguous probe can match the wrong person.

        Same rule as the post-index backstop: a runner-up at
        :data:`CROP_SECONDARY_FACE_AREA_RATIO` of the primary's area or more is not a
        bystander. A primary with no measurable box skips the ratio (nothing to divide
        by) rather than refusing a response shape that is otherwise valid.

        Raises:
            NoFaceInCropError: no face detected.
            TooManyFacesInCropError: an ambiguous second face (``stray_face_id`` empty
                — nothing was stored).
        """
        response = self.client.detect_faces(
            Image={"S3Object": {"Bucket": bucket, "Name": key}}, Attributes=["DEFAULT"]
        )
        areas = sorted(
            (
                _area(detail.get("BoundingBox") or {})
                for detail in response.get("FaceDetails") or []
            ),
            reverse=True,
        )
        if not areas:
            raise NoFaceInCropError(
                f"Rekognition detected no face in s3://{bucket}/{key}. The identity would be "
                "named with nothing to match it, so the next run would mint a duplicate."
            )
        primary = areas[0]
        if len(areas) > 1 and primary > 0:
            ratio = areas[1] / primary
            if ratio >= CROP_SECONDARY_FACE_AREA_RATIO:
                raise TooManyFacesInCropError(
                    f"crop s3://{bucket}/{key} contains a second face at {ratio:.0%} of the "
                    f"primary's area (limit {CROP_SECONDARY_FACE_AREA_RATIO:.0%}); indexing it "
                    "would store one person's vector against another person's identity"
                )

    def index_face(
        self,
        collection_id: str,
        *,
        bucket: str,
        key: str,
        external_image_id: str = "",
    ) -> FaceIndexResult:
        """Index the single face in the crop at ``s3://{bucket}/{key}``.

        :meth:`check_crop` runs first, so an unusable crop is refused with nothing
        stored. The post-index check stays as a backstop — the two calls run the
        same detector, but a disagreement must not index an ambiguous vector silently.

        Args:
            collection_id: The tenant collection.
            bucket: Bucket holding the crop. The crop must already have been
                published somewhere durable — a vector whose source image expired
                cannot be audited or re-derived.
            key: Object key of the crop.
            external_image_id: Optional Rekognition-side label. Populated with the
                entity id so a collection listing is traceable back to an identity
                without the registry, which is what makes the identity sweeper's
                registry-vs-Rekognition reconciliation possible in both directions.

        Raises:
            NoFaceInCropError: Rekognition found no face.
            TooManyFacesInCropError: a second face occupies at least
                ``CROP_SECONDARY_FACE_AREA_RATIO`` of the primary's area. From the
                backstop, ``stray_face_id`` names the vector that WAS stored.
        """
        self.check_crop(bucket=bucket, key=key)
        request: dict[str, Any] = {
            "CollectionId": collection_id,
            "Image": {"S3Object": {"Bucket": bucket, "Name": key}},
            # One face. See the module docstring — the crop is single-face by
            # construction and "largest wins" is not an acceptable tie-break when
            # the tie means the wrong person.
            "MaxFaces": 1,
            "QualityFilter": "NONE",
            "DetectionAttributes": [],
        }
        if external_image_id:
            request["ExternalImageId"] = external_image_id

        response = self.client.index_faces(**request)
        records = response.get("FaceRecords") or []
        if not records:
            unindexed = response.get("UnindexedFaces") or []
            reasons = sorted(
                {str(reason) for face in unindexed for reason in (face.get("Reasons") or [])}
            )
            raise NoFaceInCropError(
                f"IndexFaces stored no vector for s3://{bucket}/{key}: "
                f"{len(unindexed)} face(s) rejected"
                + (f" ({', '.join(reasons)})" if reasons else " and none detected")
                + ". The identity would be named with nothing to match it, so the "
                "next run would mint a duplicate."
            )

        self._reject_ambiguous_crop(response, bucket=bucket, key=key)

        face = records[0].get("Face") or {}
        face_id = str(face.get("FaceId") or "")
        if not face_id:
            raise NoFaceInCropError(
                f"IndexFaces returned a face record with no FaceId for "
                f"s3://{bucket}/{key}; the attachment cannot be keyed idempotently"
            )
        return FaceIndexResult(
            face_id=face_id,
            face_model_version=str(response.get("FaceModelVersion") or ""),
            bounding_box=dict(face.get("BoundingBox") or {}),
            image_id=str(face.get("ImageId") or ""),
        )

    def _reject_ambiguous_crop(self, response: dict[str, Any], *, bucket: str, key: str) -> None:
        """Refuse a crop whose runner-up face is comparable in size to the primary.

        ``MaxFaces=1`` means the runner-up appears in ``UnindexedFaces`` with reason
        ``EXCEEDS_MAX_FACES`` — which is precisely the signal that the crop was not
        single-face. A small bystander in the background is fine and expected; one at
        a third of the primary's area is not a bystander.

        The backstop behind :meth:`check_crop`. By now the primary's vector IS stored,
        so the error names it (``stray_face_id``) for the caller to record.
        """
        record = (response.get("FaceRecords") or [{}])[0].get("Face") or {}
        indexed = record.get("BoundingBox") or {}
        primary_area = _area(indexed)
        if primary_area <= 0:
            return
        for face in response.get("UnindexedFaces") or []:
            reasons = {str(reason) for reason in (face.get("Reasons") or [])}
            if "EXCEEDS_MAX_FACES" not in reasons:
                continue
            other = (face.get("FaceDetail") or {}).get("BoundingBox") or {}
            ratio = _area(other) / primary_area
            if ratio >= CROP_SECONDARY_FACE_AREA_RATIO:
                raise TooManyFacesInCropError(
                    f"crop s3://{bucket}/{key} contains a second face at "
                    f"{ratio:.0%} of the primary's area (limit "
                    f"{CROP_SECONDARY_FACE_AREA_RATIO:.0%}); indexing it would store "
                    "one person's vector against another person's identity",
                    stray_face_id=str(record.get("FaceId") or ""),
                )

    # ------------------------------------------------------------ the face-cluster registry
    #
    # Person-faces. The registry collection (``…-fc-*``) holds unnamed-face vectors
    # only. Its vectors are labelled with the cluster id at index time, but the label is
    # never trusted after a merge: ``FACEVEC#`` rows map a Rekognition face id to its
    # current cluster.

    def search_faces(
        self,
        collection_id: str,
        *,
        bucket: str,
        key: str,
        max_faces: int,
        threshold: float,
    ) -> list[dict[str, Any]]:
        """``SearchFacesByImage`` on the registry: ``[{face_id, similarity}]``, best first.

        A probe with no detectable face raises :class:`NoFaceInCropError`, as
        :meth:`search_face` does.
        """
        try:
            response = self.client.search_faces_by_image(
                CollectionId=collection_id,
                Image={"S3Object": {"Bucket": bucket, "Name": key}},
                MaxFaces=max_faces,
                FaceMatchThreshold=threshold,
                QualityFilter="NONE",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            message = str(exc.response.get("Error", {}).get("Message") or "")
            if code == "InvalidParameterException" and "no faces" in message.lower():
                raise NoFaceInCropError(
                    f"Rekognition found no face in s3://{bucket}/{key}"
                ) from exc
            if _missing_crop(exc):
                raise CropUnavailableError(
                    f"Rekognition could not read s3://{bucket}/{key}"
                ) from exc
            raise
        hits = [
            {
                "face_id": str((match.get("Face") or {}).get("FaceId") or ""),
                "similarity": float(match.get("Similarity") or 0.0),
            }
            for match in response.get("FaceMatches") or []
        ]
        return sorted((h for h in hits if h["face_id"]), key=lambda h: -h["similarity"])

    def compare_faces(self, *, bucket: str, source_key: str, target_key: str) -> float:
        """``CompareFaces`` of two crops: the best similarity, or 0 when no face matched.

        Takes no collection, so it never depends on index visibility, which is why
        the mint lease re-checks recent mints with it.
        """
        try:
            response = self.client.compare_faces(
                SourceImage={"S3Object": {"Bucket": bucket, "Name": source_key}},
                TargetImage={"S3Object": {"Bucket": bucket, "Name": target_key}},
                SimilarityThreshold=0,
                QualityFilter="NONE",
            )
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code")
            message = str(exc.response.get("Error", {}).get("Message") or "")
            if code == "InvalidParameterException" and "no faces" in message.lower():
                return 0.0
            if _missing_crop(exc):
                raise CropUnavailableError(
                    f"Rekognition could not read s3://{bucket}/{source_key} or {target_key}"
                ) from exc
            raise
        return max(
            (float(match.get("Similarity") or 0.0) for match in response.get("FaceMatches") or []),
            default=0.0,
        )

    def index_cluster_face(
        self, collection_id: str, *, bucket: str, key: str, cluster_id: str
    ) -> FaceIndexResult:
        """Index one registry crop (``MaxFaces=1``, ``QualityFilter=NONE``), the default
        index's call shape, labelled with *cluster_id*. :meth:`check_crop` runs first."""
        return self.index_face(collection_id, bucket=bucket, key=key, external_image_id=cluster_id)

    def list_collection_faces(self, collection_id: str) -> list[dict[str, str]]:
        """Every vector of a collection: ``[{face_id, external_image_id}]`` (paged)."""
        faces: list[dict[str, str]] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"CollectionId": collection_id, "MaxResults": 1000}
            if token:
                kwargs["NextToken"] = token
            try:
                response = self.client.list_faces(**kwargs)
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                    return faces
                raise
            faces.extend(
                {
                    "face_id": str(face.get("FaceId") or ""),
                    "external_image_id": str(face.get("ExternalImageId") or ""),
                }
                for face in response.get("Faces") or []
            )
            token = response.get("NextToken")
            if not token:
                return faces

    def delete_faces(self, collection_id: str, face_ids: list[str]) -> list[str]:
        """Delete vectors. **Not reachable from the Entity Service API role.**

        Present for the erasure worker, which imports this module in a different
        Lambda whose role does hold ``DeleteFaces`` on the tenant pattern. The API
        role deliberately does not: a request-path role able to remove a
        tenant's stored biometrics is a blast radius no route in this design needs.
        Calling this from the API Lambda gets an AccessDenied, which is the intended
        outcome — the attach route reports an orphaned vector and lets the identity sweeper
        reconcile it rather than trying to delete it.

        The one exception is the face-cluster registry collection (``…-fc-*``,
        person-faces): the API role holds ``DeleteFaces`` there, and only there,
        because the registry replaces and caps its own unnamed-face vectors.
        """
        if not face_ids:
            return []
        response = self.client.delete_faces(
            CollectionId=collection_id, FaceIds=list(face_ids)[:1000]
        )
        return [str(face_id) for face_id in response.get("DeletedFaces") or []]


def _area(box: dict[str, Any]) -> float:
    try:
        return float(box.get("Width") or 0) * float(box.get("Height") or 0)
    except (TypeError, ValueError):
        return 0.0


def resource_prefix() -> str:
    """Deployment resource prefix, for deriving collection ids."""
    return os.environ.get("RESOURCE_PREFIX", "")


def environment() -> str:
    """Deployment environment name, for deriving collection ids."""
    return os.environ.get("ENVIRONMENT", "")
