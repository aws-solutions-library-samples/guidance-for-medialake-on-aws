"""Unit tests for the Entity Service's Rekognition adapter.

This module is the whole of the deployment's tenant-collection ``IndexFaces``
privilege, so the tests are about the three ways a single call can go quietly wrong:

* **Indexing the wrong person.** ``IndexFaces`` and ``SearchFacesByImage`` both act on
  the LARGEST face in the image. A crop containing two comparable faces
  therefore stores whichever happened to be bigger — one person's vector against
  another person's identity — and nothing in the response says so unless you look at
  ``UnindexedFaces``.
* **Storing nothing and reporting success.** A named identity with no vector cannot be
  matched by a later run, so the next run mints a duplicate, and no data records why.
* **Losing the model version.** A similarity score is meaningless without the model
  that produced it, and the version is pinned per collection — so it has to
  come back from creation or description, not be assumed.

"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from infra.rekognition import (
    CROP_SECONDARY_FACE_AREA_RATIO,
    NoFaceInCropError,
    RekognitionClient,
    TooManyFacesInCropError,
)

COLLECTION = "mlake-dev-t-tenant-1-a1a1a1a1"
BUCKET = "mlake-dev-derived"
KEY = "tenants/tenant-1/faces/e-1/crop-0.jpg"


def _client(**responses) -> tuple[RekognitionClient, MagicMock]:
    raw = MagicMock()
    # One face, unless a test says otherwise: index_face checks the crop first.
    raw.detect_faces.return_value = _detect_response(1.0)
    for name, value in responses.items():
        if isinstance(value, Exception):
            getattr(raw, name).side_effect = value
        else:
            getattr(raw, name).return_value = value
    return RekognitionClient(raw), raw


def _detect_response(*areas: float) -> dict:
    """``DetectFaces`` with one face per area (a ``Width`` of ``area`` and unit height)."""
    return {
        "FaceDetails": [
            {"BoundingBox": {"Left": 0.0, "Top": 0.0, "Width": area, "Height": 1.0}}
            for area in areas
        ]
    }


def _already_exists() -> ClientError:
    return ClientError(
        {"Error": {"Code": "ResourceAlreadyExistsException", "Message": "exists"}},
        "CreateCollection",
    )


def _index_response(*, runner_up_ratio: float | None = None) -> dict:
    """A response whose primary face has area exactly 1.0.

    A unit primary makes the runner-up's ratio exactly its own area, so a threshold
    test can sit ON the boundary without a float round-trip deciding the result — a
    sqrt-derived box would drift by an epsilon and make the inclusive comparison look
    exclusive.
    """
    response: dict = {
        "FaceRecords": [
            {
                "Face": {
                    "FaceId": "face-abc",
                    "ImageId": "img-1",
                    "BoundingBox": {"Left": 0.1, "Top": 0.1, "Width": 1.0, "Height": 1.0},
                }
            }
        ],
        "FaceModelVersion": "7.0",
        "UnindexedFaces": [],
    }
    if runner_up_ratio is not None:
        response["UnindexedFaces"] = [
            {
                "Reasons": ["EXCEEDS_MAX_FACES"],
                "FaceDetail": {
                    "BoundingBox": {
                        "Left": 0.5,
                        "Top": 0.1,
                        "Width": runner_up_ratio,
                        "Height": 1.0,
                    }
                },
            }
        ]
    return response


class TestCollectionProvisioning:
    def test_creates_and_returns_the_pinned_model_version(self):
        client, raw = _client(
            create_collection={"FaceModelVersion": "7.0", "CollectionArn": "arn:aws:...:c"}
        )
        assert client.create_collection(COLLECTION) == {
            "face_model_version": "7.0",
            "arn": "arn:aws:...:c",
        }
        raw.create_collection.assert_called_once_with(CollectionId=COLLECTION)

    def test_already_exists_is_success_and_falls_back_to_describe(self):
        """A retry of the provisioning winner — or a collection left behind by a
        rolled-back registry write — must converge, not fail an attachment. And the
        model version still has to come back, because the registry row pins it and a
        row without one cannot be reconciled."""
        client, raw = _client(
            create_collection=_already_exists(),
            describe_collection={
                "FaceModelVersion": "6.0",
                "CollectionARN": "arn:aws:...:c",
                "FaceCount": 412,
            },
        )
        result = client.create_collection(COLLECTION)
        assert result["face_model_version"] == "6.0"
        raw.describe_collection.assert_called_once_with(CollectionId=COLLECTION)

    def test_any_other_client_error_still_raises(self):
        client, _ = _client(
            create_collection=ClientError(
                {"Error": {"Code": "ProvisionedThroughputExceededException"}}, "CreateCollection"
            )
        )
        with pytest.raises(ClientError):
            client.create_collection(COLLECTION)

    def test_describe_accepts_either_arn_spelling(self):
        """Rekognition returns ``CollectionARN`` from DescribeCollection and
        ``CollectionArn`` from CreateCollection. Reading only one leaves the registry
        row's ``arn`` empty on the already-exists path."""
        client, _ = _client(describe_collection={"CollectionArn": "arn:alt"})
        assert client.describe_collection(COLLECTION)["arn"] == "arn:alt"


class TestSingleFaceIndexing:
    def test_asks_for_exactly_one_face_with_no_quality_filter(self):
        """``MaxFaces=1`` because the crop is single-face by construction.
        ``QualityFilter="NONE"`` because the design records the measurement that made
        absolute quality gates a fairness liability: on a two-hour broadcast a
        brightness ceiling rejected 98–100% of the lightest-lit people's faces while
        passing 89% of a dark-skinned anchor's. Ranking is relative, upstream."""
        client, raw = _client(index_faces=_index_response())
        client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        request = raw.index_faces.call_args.kwargs
        assert request["MaxFaces"] == 1
        assert request["QualityFilter"] == "NONE"
        assert request["Image"] == {"S3Object": {"Bucket": BUCKET, "Name": KEY}}

    def test_returns_the_face_id_model_version_and_box(self):
        client, _ = _client(index_faces=_index_response())
        result = client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        assert result.face_id == "face-abc"
        assert result.face_model_version == "7.0"
        assert result.image_id == "img-1"
        assert result.bounding_box["Left"] == 0.1

    def test_the_external_image_id_is_sent_when_supplied(self):
        """The entity id on the Rekognition side is what lets the sweeper walk the
        collection and find rows for its vectors, not only the reverse."""
        client, raw = _client(index_faces=_index_response())
        client.index_face(COLLECTION, bucket=BUCKET, key=KEY, external_image_id="e-1")
        assert raw.index_faces.call_args.kwargs["ExternalImageId"] == "e-1"

    def test_the_external_image_id_is_omitted_when_blank(self):
        client, raw = _client(index_faces=_index_response())
        client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        assert "ExternalImageId" not in raw.index_faces.call_args.kwargs

    def test_no_face_raises_with_the_rejection_reasons(self):
        client, _ = _client(
            index_faces={
                "FaceRecords": [],
                "UnindexedFaces": [{"Reasons": ["LOW_CONFIDENCE", "SMALL_BOUNDING_BOX"]}],
            }
        )
        with pytest.raises(NoFaceInCropError, match="LOW_CONFIDENCE"):
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)

    def test_no_face_and_no_rejections_still_raises(self):
        client, _ = _client(index_faces={"FaceRecords": [], "UnindexedFaces": []})
        with pytest.raises(NoFaceInCropError, match="none detected"):
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)

    def test_a_face_record_without_an_id_raises(self):
        """The attachment transaction is keyed on the face id; without one the write
        cannot be made idempotent and a retry would double-count."""
        client, _ = _client(
            index_faces={"FaceRecords": [{"Face": {"BoundingBox": {}}}], "FaceModelVersion": "7.0"}
        )
        with pytest.raises(NoFaceInCropError, match="no FaceId"):
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)


class TestAmbiguousCropRejection:
    """The post-index BACKSTOP. By the time it fires the vector is stored, so it must
    name the stray face for the caller to record."""

    def test_a_comparable_second_face_is_refused(self):
        client, _ = _client(index_faces=_index_response(runner_up_ratio=0.5))
        with pytest.raises(TooManyFacesInCropError, match="second face"):
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)

    def test_the_backstop_names_the_vector_it_could_not_prevent(self):
        client, _ = _client(index_faces=_index_response(runner_up_ratio=0.5))
        with pytest.raises(TooManyFacesInCropError) as excinfo:
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        assert excinfo.value.stray_face_id == "face-abc"

    def test_a_small_bystander_is_tolerated(self):
        """A face in the background is expected in real footage; refusing those would
        make most crops unusable. The threshold is what separates a bystander from an
        ambiguity."""
        client, _ = _client(index_faces=_index_response(runner_up_ratio=0.1))
        assert client.index_face(COLLECTION, bucket=BUCKET, key=KEY).face_id == "face-abc"

    @pytest.mark.parametrize(
        ("ratio", "refused"),
        [
            (CROP_SECONDARY_FACE_AREA_RATIO - 0.05, False),
            (CROP_SECONDARY_FACE_AREA_RATIO, True),
            (CROP_SECONDARY_FACE_AREA_RATIO + 0.05, True),
        ],
    )
    def test_the_threshold_is_inclusive(self, ratio, refused):
        client, _ = _client(index_faces=_index_response(runner_up_ratio=ratio))
        if refused:
            with pytest.raises(TooManyFacesInCropError):
                client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        else:
            assert client.index_face(COLLECTION, bucket=BUCKET, key=KEY).face_id

    def test_an_unindexed_face_rejected_for_another_reason_is_not_an_ambiguity(self):
        """Only ``EXCEEDS_MAX_FACES`` means "there was a second face we did not
        index". A face Rekognition rejected for low confidence says nothing about
        whether the crop was single-face."""
        client, _ = _client(
            index_faces={
                **_index_response(),
                "UnindexedFaces": [
                    {
                        "Reasons": ["LOW_CONFIDENCE"],
                        "FaceDetail": {"BoundingBox": {"Width": 0.5, "Height": 0.5}},
                    }
                ],
            }
        )
        assert client.index_face(COLLECTION, bucket=BUCKET, key=KEY).face_id == "face-abc"

    def test_a_primary_with_no_measurable_box_skips_the_check(self):
        """Cannot compute a ratio against zero. Skipping is right: the alternative is
        refusing every crop whose response omitted a bounding box, which would fail
        attachments for a response shape that is otherwise valid."""
        client, _ = _client(
            index_faces={
                "FaceRecords": [{"Face": {"FaceId": "face-abc", "BoundingBox": {}}}],
                "FaceModelVersion": "7.0",
                "UnindexedFaces": [
                    {
                        "Reasons": ["EXCEEDS_MAX_FACES"],
                        "FaceDetail": {"BoundingBox": {"Width": 0.9, "Height": 0.9}},
                    }
                ],
            }
        )
        assert client.index_face(COLLECTION, bucket=BUCKET, key=KEY).face_id == "face-abc"


class TestTheCropIsCheckedBeforeAnythingIsStored:
    """``IndexFaces`` stores the vector before its response can show a second face, and
    the API role cannot delete one — so the refusal has to come from ``DetectFaces``."""

    def test_an_ambiguous_crop_never_reaches_index_faces(self):
        client, raw = _client(detect_faces=_detect_response(1.0, 0.5))
        with pytest.raises(TooManyFacesInCropError) as excinfo:
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        raw.index_faces.assert_not_called()
        assert excinfo.value.stray_face_id == ""

    def test_a_crop_with_no_face_never_reaches_index_faces(self):
        client, raw = _client(detect_faces={"FaceDetails": []})
        with pytest.raises(NoFaceInCropError, match="detected no face"):
            client.index_face(COLLECTION, bucket=BUCKET, key=KEY)
        raw.index_faces.assert_not_called()

    def test_a_small_bystander_passes_the_check(self):
        client, raw = _client(
            detect_faces=_detect_response(1.0, 0.1), index_faces=_index_response()
        )
        assert client.index_face(COLLECTION, bucket=BUCKET, key=KEY).face_id == "face-abc"
        raw.index_faces.assert_called_once()

    @pytest.mark.parametrize(
        ("ratio", "refused"),
        [
            (CROP_SECONDARY_FACE_AREA_RATIO - 0.05, False),
            (CROP_SECONDARY_FACE_AREA_RATIO, True),
            (CROP_SECONDARY_FACE_AREA_RATIO + 0.05, True),
        ],
    )
    def test_the_check_uses_the_same_inclusive_threshold(self, ratio, refused):
        client, _ = _client(detect_faces=_detect_response(1.0, ratio))
        if refused:
            with pytest.raises(TooManyFacesInCropError):
                client.check_crop(bucket=BUCKET, key=KEY)
        else:
            client.check_crop(bucket=BUCKET, key=KEY)

    def test_the_faces_are_compared_largest_first_whatever_order_they_come_in(self):
        client, _ = _client(detect_faces=_detect_response(0.1, 1.0, 0.5))
        with pytest.raises(TooManyFacesInCropError):
            client.check_crop(bucket=BUCKET, key=KEY)

    def test_the_check_reads_the_same_object(self):
        client, raw = _client()
        client.check_crop(bucket=BUCKET, key=KEY)
        assert raw.detect_faces.call_args.kwargs["Image"] == {
            "S3Object": {"Bucket": BUCKET, "Name": KEY}
        }


class TestDeleteFaces:
    def test_returns_the_deleted_ids(self):
        client, raw = _client(delete_faces={"DeletedFaces": ["face-abc", "face-def"]})
        assert client.delete_faces(COLLECTION, ["face-abc", "face-def"]) == [
            "face-abc",
            "face-def",
        ]
        raw.delete_faces.assert_called_once()

    def test_an_empty_list_makes_no_call(self):
        client, raw = _client()
        assert client.delete_faces(COLLECTION, []) == []
        raw.delete_faces.assert_not_called()

    def test_the_batch_is_capped_at_the_api_limit(self):
        client, raw = _client(delete_faces={"DeletedFaces": []})
        client.delete_faces(COLLECTION, [f"face-{index}" for index in range(1500)])
        assert len(raw.delete_faces.call_args.kwargs["FaceIds"]) == 1000


class TestSearchFace:
    """`search_face` (person-evidence-bindings F3) — the identify route's read.

    The quiet failure here is a match against NOBODY: a face indexed without an
    `ExternalImageId` (drift the sweeper reconciles) still matches and still
    carries a similarity, and surfacing it would hand the caller a score with no
    identity attached — which reads as an answer and is not one.
    """

    def _search_response(self, *matches) -> dict:
        return {
            "FaceMatches": [
                {
                    "Similarity": similarity,
                    "Face": {"FaceId": face_id, "ExternalImageId": entity_id},
                }
                for entity_id, face_id, similarity in matches
            ]
        }

    def test_resolves_matches_to_entity_ids_best_first(self):
        client, raw = _client(
            search_faces_by_image=self._search_response(("e-2", "f-2", 84.0), ("e-1", "f-1", 99.1))
        )
        candidates = client.search_face(
            COLLECTION, bucket=BUCKET, key=KEY, max_candidates=5, min_similarity=80.0
        )
        assert [(c["entity_id"], c["similarity"]) for c in candidates] == [
            ("e-1", 99.1),
            ("e-2", 84.0),
        ]
        kwargs = raw.search_faces_by_image.call_args.kwargs
        assert kwargs["CollectionId"] == COLLECTION
        assert kwargs["FaceMatchThreshold"] == 80.0
        assert kwargs["MaxFaces"] == 5

    def test_a_match_with_no_external_image_id_is_filtered_not_surfaced(self):
        """A similarity score against nobody is not an identification."""
        client, _raw = _client(
            search_faces_by_image=self._search_response(
                ("", "f-orphan", 99.9), ("e-1", "f-1", 90.0)
            )
        )
        candidates = client.search_face(
            COLLECTION, bucket=BUCKET, key=KEY, max_candidates=5, min_similarity=80.0
        )
        assert [c["entity_id"] for c in candidates] == ["e-1"]

    def test_a_probe_with_no_face_raises_the_same_refusal_as_indexing(self):
        """ "No candidates" and "no face in your image" must not be conflatable."""
        error = ClientError(
            {
                "Error": {
                    "Code": "InvalidParameterException",
                    "Message": "There are no faces in the image.",
                }
            },
            "SearchFacesByImage",
        )
        client, _raw = _client(search_faces_by_image=error)
        with pytest.raises(NoFaceInCropError):
            client.search_face(
                COLLECTION, bucket=BUCKET, key=KEY, max_candidates=5, min_similarity=80.0
            )

    def test_any_other_client_error_propagates(self):
        error = ClientError(
            {"Error": {"Code": "ResourceNotFoundException", "Message": "no collection"}},
            "SearchFacesByImage",
        )
        client, _raw = _client(search_faces_by_image=error)
        with pytest.raises(ClientError):
            client.search_face(
                COLLECTION, bucket=BUCKET, key=KEY, max_candidates=5, min_similarity=80.0
            )
