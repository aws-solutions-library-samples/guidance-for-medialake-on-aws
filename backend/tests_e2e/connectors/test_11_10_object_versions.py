"""S3 object versions end to end.

Runs against the versioning-enabled connector bucket of a deployed stack (see
``tests_e2e/conftest.py`` for the environment). Run it on an EventsV2 Region as well
as a classic one: the connector's S3 events take a different route on each,
and the behaviour here must not depend on which.

A representation version is named by an opaque ``versionId`` and labelled ``v1``,
``v2``… by storage order; ``objectVersionId`` is the S3 version it captured. Restore
asks the connector to copy the old bytes back as the newest object version, so
the connector under test must be ``uploadPermission: read_write``.
"""

from __future__ import annotations

import json
import time
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

#: The source purpose in its ``type/subtype`` spelling (``assets/domain/purposes.py``).
SOURCE_ORIGINAL = "source/original"


def _source_rep_id(helpers, asset_id: str) -> str:
    data = helpers.api.data(f"assets/{asset_id}?include=representations") or {}
    for rep in data.get("representations") or []:
        if SOURCE_ORIGINAL in (rep.get("purposes") or []):
            return rep.get("representationId") or rep.get("id")
    raise AssertionError(f"no {SOURCE_ORIGINAL} representation on {asset_id}: {data}")


def _listing(helpers, asset_id: str, rep_id: str) -> dict:
    return helpers.api.data(f"assets/{asset_id}/representations/{rep_id}/versions") or {}


def _rows(helpers, asset_id: str, rep_id: str) -> list[dict]:
    return _listing(helpers, asset_id, rep_id).get("versions") or []


def _count(helpers, asset_id: str, rep_id: str) -> int:
    return len(_rows(helpers, asset_id, rep_id))


def _by_label(rows: list[dict], label: str) -> dict:
    row = next((r for r in rows if r.get("label") == label), None)
    assert row is not None, f"no {label} in {[r.get('label') for r in rows]}"
    return row


def _wait_count(helpers, asset_id: str, rep_id: str, n: int, timeout: float = 180) -> None:
    helpers.wait_for(
        lambda: _count(helpers, asset_id, rep_id) >= n,
        timeout=timeout,
        interval=6,
        desc=f"representation {rep_id} with {n} versions",
    )


def _fetch_version_bytes(helpers, asset_id: str, rep_id: str, version_id: str | None) -> bytes:
    constraints: dict = {"representationId": rep_id}
    if version_id is not None:
        constraints["representationVersionId"] = version_id
    data = helpers.api.post(
        f"assets/{asset_id}/resolve",
        {
            "accepts": [SOURCE_ORIGINAL],
            "components": "primary",
            "sign": True,
            "constraints": constraints,
        },
        expected=(200,),
    )["data"]
    (component,) = data["components"]
    location = component.get("location") or {}
    url = location.get("signedUrl") or location.get("signed_url")
    assert url, f"no signed url: {json.dumps(data)[:500]}"
    with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310  # nosec B310
        return resp.read()


@pytest.fixture(scope="module")
def versioned(helpers):
    """One key overwritten twice with different bytes: v1, v2, v3."""
    bodies = [helpers.unique_png(f"versions-{n}") for n in (1, 2, 3)]
    key = helpers.upload("versions.png", bodies[0])
    reg = helpers.wait_registration(key, {"registered"})
    asset_id = reg["assetId"]
    rep_id = _source_rep_id(helpers, asset_id)
    for n, body in enumerate(bodies[1:], start=2):
        helpers.upload("versions.png", body)
        _wait_count(helpers, asset_id, rep_id, n)
    return {"key": key, "asset_id": asset_id, "rep_id": rep_id, "bodies": bodies}


class TestNewS3Versions:
    def test_each_overwrite_with_new_bytes_is_a_new_version(self, helpers, versioned):
        rows = _rows(helpers, versioned["asset_id"], versioned["rep_id"])
        assert [r["label"] for r in rows] == ["v1", "v2", "v3"], rows
        assert len({r["versionId"] for r in rows}) == 3, rows
        assert [r["current"] for r in rows] == [False, False, True], rows

    def test_every_version_names_the_s3_version_it_captured(self, helpers, s3, bucket, versioned):
        rows = _rows(helpers, versioned["asset_id"], versioned["rep_id"])
        listing = s3.list_object_versions(Bucket=bucket, Prefix=versioned["key"])
        s3_ids = {
            v["VersionId"] for v in listing.get("Versions", []) if v["Key"] == versioned["key"]
        }
        assert {r.get("objectVersionId") for r in rows} <= s3_ids, (rows, s3_ids)
        assert all(r.get("objectVersionId") for r in rows), rows

    def test_the_listing_names_the_current_version(self, helpers, versioned):
        listing = _listing(helpers, versioned["asset_id"], versioned["rep_id"])
        current = _by_label(listing["versions"], "v3")
        assert listing["currentVersionId"] == current["versionId"], listing
        assert listing["currentDetail"]["label"] == "v3", listing

    def test_current_resolve_serves_the_newest_bytes(self, helpers, versioned):
        got = _fetch_version_bytes(helpers, versioned["asset_id"], versioned["rep_id"], None)
        assert got == versioned["bodies"][2]

    def test_v1_resolves_to_v1_bytes(self, helpers, versioned):
        v1 = _by_label(_rows(helpers, versioned["asset_id"], versioned["rep_id"]), "v1")
        got = _fetch_version_bytes(
            helpers, versioned["asset_id"], versioned["rep_id"], v1["versionId"]
        )
        assert got == versioned["bodies"][0]

    def test_one_version_reads_by_its_id(self, helpers, versioned):
        asset_id, rep_id = versioned["asset_id"], versioned["rep_id"]
        v2 = _by_label(_rows(helpers, asset_id, rep_id), "v2")
        one = helpers.api.data(
            f"assets/{asset_id}/representations/{rep_id}/versions/{v2['versionId']}"
        )
        assert one["versionId"] == v2["versionId"], one
        assert one["label"] == "v2", one

    def test_same_bytes_again_adds_no_version(self, helpers, versioned):
        """The same bytes touch the current version instead of adding one."""
        helpers.upload("versions.png", versioned["bodies"][2])
        time.sleep(45)  # let the event flow through the Worker
        assert _count(helpers, versioned["asset_id"], versioned["rep_id"]) == 3

    def test_same_bytes_again_updates_last_seen(self, helpers, versioned):
        listing = _listing(helpers, versioned["asset_id"], versioned["rep_id"])
        current = listing.get("currentDetail") or {}
        assert current.get("lastSeenAt"), listing
        assert current.get("lastSeenObjectVersionId"), listing


class TestDerivativeSlots:
    def test_each_version_lists_what_was_rendered_from_it(self, helpers, versioned):
        """The default image pipeline renders a thumbnail per version."""
        asset_id, rep_id = versioned["asset_id"], versioned["rep_id"]

        def _rendered():
            rows = _rows(helpers, asset_id, rep_id)
            return all(r.get("derivatives") for r in rows) and rows

        rows = helpers.wait_for(_rendered, timeout=600, interval=15, desc="a slot per version")
        produced = [{d["representationId"] for d in r["derivatives"]} for r in rows or []]
        assert all(produced), rows


class TestRestore:
    def test_restoring_v1_copies_it_back_as_the_newest_version(self, helpers, versioned):
        asset_id, rep_id = versioned["asset_id"], versioned["rep_id"]
        v1 = _by_label(_rows(helpers, asset_id, rep_id), "v1")
        before = _count(helpers, asset_id, rep_id)
        answer = helpers.api.post(
            f"assets/{asset_id}/representations/{rep_id}/versions/{v1['versionId']}/restore",
            expected=(202,),
        )["data"]
        assert answer["status"] == "requested", answer
        assert answer["objectVersionId"] == v1["objectVersionId"], answer

        _wait_count(helpers, asset_id, rep_id, before + 1)
        newest = _rows(helpers, asset_id, rep_id)[-1]
        assert newest["current"] is True, newest
        assert newest.get("restoredFrom") == v1["versionId"], newest
        assert newest["objectVersionId"] != v1["objectVersionId"], newest
        assert _fetch_version_bytes(helpers, asset_id, rep_id, None) == versioned["bodies"][0]

    def test_restoring_an_unknown_version_is_404(self, helpers, versioned):
        asset_id, rep_id = versioned["asset_id"], versioned["rep_id"]
        helpers.api.post(
            f"assets/{asset_id}/representations/{rep_id}/versions/01NOSUCHVERSION0000000000/restore",
            expected=(404,),
        )


class TestObjectVersionRemoval:
    def test_removing_a_noncurrent_s3_version_marks_it_not_restorable(
        self, helpers, s3, bucket, versioned
    ):
        asset_id, rep_id = versioned["asset_id"], versioned["rep_id"]
        v1 = _by_label(_rows(helpers, asset_id, rep_id), "v1")
        s3.delete_object(Bucket=bucket, Key=versioned["key"], VersionId=v1["objectVersionId"])

        def _marked():
            rows = _rows(helpers, asset_id, rep_id)
            row = next((r for r in rows if r["versionId"] == v1["versionId"]), None)
            return row is None or row.get("restorable") is False

        helpers.wait_for(_marked, timeout=180, interval=10, desc="v1 not restorable")
        helpers.api.post(
            f"assets/{asset_id}/representations/{rep_id}/versions/{v1['versionId']}/restore",
            expected=(404, 409),
        )
        asset = helpers.asset(asset_id)
        assert asset.get("status") not in ("deleted", "trashed"), asset


class TestExplicitLinking:
    def test_annotation_after_upload_merges_into_the_target(self, helpers, s3, bucket, versioned):
        if not hasattr(s3, "put_object_annotation"):
            pytest.fail("boto3 has no put_object_annotation; upgrade it to run this test")
        # A key no other suite uses: the run prefix is shared by the whole session, and
        # this key ends up as a version of another asset (test_11_2 uploads linked.png).
        key = helpers.upload("version-link.png", helpers.unique_png("version-link"))
        reg = helpers.wait_registration(key, {"registered"})
        standalone = reg["assetId"]
        assert standalone != versioned["asset_id"]

        payload = json.dumps(
            {"assetId": versioned["asset_id"], "representationId": versioned["rep_id"]}
        ).encode()
        s3.put_object_annotation(
            Bucket=bucket,
            Key=key,
            AnnotationName="medialake.version-of",
            AnnotationPayload=payload,
        )

        helpers.wait_for(
            lambda: helpers.registration(key).get("assetId") == versioned["asset_id"],
            timeout=180,
            interval=10,
            desc="linked object registered to the target asset",
        )
        helpers.api.get(f"assets/{standalone}")
        # The standalone asset is deleted. The authorizer answers 403 for an asset
        # that does not exist, so its existence is not disclosed.
        assert helpers.api.last_status in (403, 404)


# ---------------------------------------------------------------------------
# Hashless versions: no CRC64NVME, nothing comparable, same size
# ---------------------------------------------------------------------------


def _put_hashless(s3, bucket, key: str, body: bytes, *, multipart: bool) -> str:
    """Upload without a CRC64NVME and return the new S3 version id.

    A single PUT with SHA-1 and a one-part multipart upload with SHA-256 (COMPOSITE) give
    the same bytes two incomparable checksums and two different ETags, so only the
    computed CRC64NVME can tell whether the bytes changed.
    """
    if not multipart:
        return s3.put_object(Bucket=bucket, Key=key, Body=body, ChecksumAlgorithm="SHA1")[
            "VersionId"
        ]
    upload = s3.create_multipart_upload(Bucket=bucket, Key=key, ChecksumAlgorithm="SHA256")
    part = s3.upload_part(
        Bucket=bucket,
        Key=key,
        UploadId=upload["UploadId"],
        PartNumber=1,
        Body=body,
        ChecksumAlgorithm="SHA256",
    )
    done = s3.complete_multipart_upload(
        Bucket=bucket,
        Key=key,
        UploadId=upload["UploadId"],
        MultipartUpload={
            "Parts": [
                {"PartNumber": 1, "ETag": part["ETag"], "ChecksumSHA256": part["ChecksumSHA256"]}
            ]
        },
    )
    return done["VersionId"]


@pytest.fixture(scope="module")
def hashless(helpers, s3, bucket):
    key = f"{helpers.run_prefix}/hashless.png"
    first = helpers.unique_png("hashless-1")
    _put_hashless(s3, bucket, key, first, multipart=False)
    asset_id = helpers.wait_registration(key, {"registered"})["assetId"]
    return {
        "key": key,
        "asset_id": asset_id,
        "rep_id": _source_rep_id(helpers, asset_id),
        "first": first,
    }


class TestHashlessVersions:
    def test_the_same_bytes_without_a_comparable_checksum_add_no_version(
        self, helpers, s3, bucket, hashless
    ):
        """Held until the CRC64NVME is computed, then touched: no version, no pipeline."""
        asset_id, rep_id = hashless["asset_id"], hashless["rep_id"]
        object_version_id = _put_hashless(
            s3, bucket, hashless["key"], hashless["first"], multipart=True
        )

        def _seen():
            current = _listing(helpers, asset_id, rep_id).get("currentDetail") or {}
            return current.get("lastSeenObjectVersionId") == object_version_id

        helpers.wait_for(_seen, timeout=240, interval=8, desc="held version touched")
        assert _count(helpers, asset_id, rep_id) == 1

    def test_other_bytes_of_the_same_size_are_a_new_version(self, helpers, s3, bucket, hashless):
        asset_id, rep_id = hashless["asset_id"], hashless["rep_id"]
        # Compressed PNGs vary in length; take the first other image of the same size.
        other = next(
            body
            for n in range(2, 400)
            if len(body := helpers.unique_png(f"hashless-{n}")) == len(hashless["first"])
        )
        _put_hashless(s3, bucket, hashless["key"], other, multipart=True)
        _wait_count(helpers, asset_id, rep_id, 2)
        assert _fetch_version_bytes(helpers, asset_id, rep_id, None) == other
