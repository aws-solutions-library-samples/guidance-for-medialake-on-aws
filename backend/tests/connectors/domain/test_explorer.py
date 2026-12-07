"""S3 Explorer domain logic (pure)."""

from datetime import UTC, datetime

from connectors.domain.explorer import (
    ExplorerObject,
    classify_registration,
    restore_status_from_head,
    shape_listing,
    validate_prefix,
)


class TestShapeListing:
    def test_splits_folders_and_objects_and_drops_placeholder(self):
        resp = {
            "CommonPrefixes": [{"Prefix": "media/videos/"}, {"Prefix": "media/images/"}],
            "Contents": [
                {"Key": "media/", "Size": 0},  # folder placeholder — dropped
                {
                    "Key": "media/clip.mp4",
                    "Size": 2048,
                    "StorageClass": "STANDARD",
                    "ETag": '"abc"',
                    "LastModified": datetime(2026, 7, 8, tzinfo=UTC),
                },
            ],
            "IsTruncated": True,
            "NextContinuationToken": "tok-123",
        }
        listing = shape_listing(resp, "media/")
        assert list(listing.folders) == ["media/videos/", "media/images/"]
        assert len(listing.objects) == 1
        obj = listing.objects[0]
        assert obj.name == "clip.mp4"
        assert obj.size == 2048
        assert obj.etag == "abc"
        assert listing.next_token == "tok-123"

    def test_not_truncated_has_no_token(self):
        listing = shape_listing({"Contents": [], "IsTruncated": False}, "")
        assert listing.next_token is None
        assert listing.to_dict()["hasMore"] is False

    def test_to_dict_folder_names(self):
        listing = shape_listing({"CommonPrefixes": [{"Prefix": "a/b/c/"}]}, "a/b/")
        assert listing.to_dict()["folders"][0] == {"prefix": "a/b/c/", "name": "c"}


class TestValidatePrefix:
    def test_root_is_valid(self):
        assert validate_prefix("") is True

    def test_valid_nested_prefix(self):
        assert validate_prefix("media/raw/2026/") is True

    def test_rejects_leading_slash_traversal_and_double_slash(self):
        assert validate_prefix("/media") is False
        assert validate_prefix("media/../etc") is False
        assert validate_prefix("media//raw") is False

    def test_rejects_control_characters(self):
        assert validate_prefix("media/\x01bad") is False


class TestRestoreStatus:
    def test_hot_class_is_available(self):
        assert restore_status_from_head("STANDARD", None) == "available"

    def test_glacier_not_restored(self):
        assert restore_status_from_head("GLACIER", None) == "not-restored"

    def test_glacier_instant_retrieval_is_readable_without_a_restore(self):
        # Parity with the asset service: GLACIER_IR answers a plain GET.
        assert restore_status_from_head("GLACIER_IR", None) == "available"

    def test_glacier_restoring(self):
        assert restore_status_from_head("GLACIER", 'ongoing-request="true"') == "restoring"

    def test_glacier_restored(self):
        header = 'ongoing-request="false", expiry-date="Wed, 10 Jul 2026 00:00:00 GMT"'
        assert restore_status_from_head("DEEP_ARCHIVE", header) == "restored"


class TestClassifyRegistration:
    def test_registered_asset(self):
        out = classify_registration(asset_hit={"decision": "new_asset", "assetId": "a1"})
        assert out["status"] == "registered"
        assert out["assetId"] == "a1"

    def test_no_op(self):
        assert classify_registration(asset_hit={"decision": "no_op"})["status"] == "no_op"

    def test_duplicate_review(self):
        out = classify_registration(asset_hit={"decision": "duplicate_review"})
        assert out["status"] == "duplicate_review"

    def test_failed_from_hr_item(self):
        out = classify_registration(
            hr_item={"error_code": "ACCESS_DENIED", "failure_class": "delivery"}
        )
        assert out["status"] == "failed"
        assert out["errorCode"] == "ACCESS_DENIED"

    def test_prefix_excluded(self):
        assert classify_registration(prefix_matched=False)["status"] == "prefix_excluded"

    def test_pending_when_unknown(self):
        assert classify_registration(prefix_matched=True)["status"] == "pending"


def test_explorer_object_to_dict():
    d = ExplorerObject(key="k", name="k", size=1, storage_class="GLACIER").to_dict()
    assert d["storageClass"] == "GLACIER"
    assert d["key"] == "k"


class TestOutsideRoot:
    """An object outside the connector's bucket or base prefix can never register through it."""

    def test_outside_the_root_wins_over_every_other_signal(self):
        from connectors.domain.explorer import classify_registration

        out = classify_registration(
            asset_hit={"decision": "new_asset", "assetId": "a1"}, prefix_matched=True, in_root=False
        )
        assert out == {"status": "outside_root"}

    def test_in_root_keeps_the_existing_states(self):
        from connectors.domain.explorer import classify_registration

        assert classify_registration(in_root=True)["status"] == "pending"

    def test_bucket_and_prefix_decide_membership(self):
        from connectors.domain.explorer import in_storage_root

        assert in_storage_root("s3://b/in/x.png", bucket="b", prefix="in/")
        assert in_storage_root("s3://b/any/x.png", bucket="b", prefix=None)
        assert not in_storage_root("s3://other/in/x.png", bucket="b", prefix="in/")
        assert not in_storage_root("s3://b/out/x.png", bucket="b", prefix="in/")
        assert not in_storage_root("s3://b", bucket="b", prefix="")
        assert not in_storage_root("in/x.png", bucket="b", prefix="")

    def test_a_key_with_query_characters_is_kept_whole(self):
        from connectors.domain.explorer import in_storage_root

        assert in_storage_root("s3://b/in/a?b#c.png", bucket="b", prefix="in/")
