"""Complete and abort claim the terminal state atomically.

``complete_upload`` required ``status == pending`` in memory and then wrote
``completed`` unconditionally; ``abort_upload`` never checked status and wrote
``aborted`` unconditionally. Two requests that both read ``pending`` raced S3
and last-write-won the status, so an abort could relabel a completed (and
Asset-registered) upload, or a complete could register an Asset for a session
that then read as aborted.

Both now claim ``pending → completing`` / ``pending → aborting`` with a
conditional update BEFORE any S3 side effect; the loser gets a 409 naming the
state that won, and every later terminal write is conditioned on the claim.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

TABLE = os.environ["ASSET_UPLOADS_TABLE"]
TENANT = "t-1"
USER = "user-1"
UPLOAD_ID = "up-race"
KEY = f"assets/{USER}/abc/clip.mp4"


def _create_table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    return ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _seed(status="pending", **extra):
    from utils import dynamodb as ddb_mod

    table = ddb_mod.dynamodb.Table(TABLE)
    item = {
        **ddb_mod.session_key(TENANT, UPLOAD_ID),
        "uploadId": UPLOAD_ID,
        "userId": USER,
        "status": status,
        "s3Key": KEY,
        "fileName": "clip.mp4",
        "fileSize": 10,
        "fileType": "video/mp4",
        "isMultipart": False,
        **extra,
    }
    table.put_item(Item=item)
    return table


def _status(table) -> str:
    from utils import dynamodb as ddb_mod

    return table.get_item(Key=ddb_mod.session_key(TENANT, UPLOAD_ID))["Item"]["status"]


@pytest.fixture
def aws():
    with mock_aws():
        from utils import dynamodb as ddb_mod

        # The module-level resource was created at import time (outside moto);
        # rebind it to one inside the mock for the duration of the test.
        original = ddb_mod.dynamodb
        ddb_mod.dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        try:
            yield _create_table()
        finally:
            ddb_mod.dynamodb = original


class TestRepositoryClaim:
    def test_claim_wins_from_the_expected_state(self, aws):
        from utils.dynamodb import update_upload_status

        table = _seed()
        update_upload_status(TABLE, UPLOAD_ID, "completing", TENANT, expected_status="pending")
        assert _status(table) == "completing"

    def test_second_claim_loses_and_learns_the_winner(self, aws):
        from utils.dynamodb import UploadStateConflict, update_upload_status

        _seed()
        update_upload_status(TABLE, UPLOAD_ID, "completing", TENANT, expected_status="pending")

        with pytest.raises(UploadStateConflict) as exc:
            update_upload_status(TABLE, UPLOAD_ID, "aborting", TENANT, expected_status="pending")

        assert exc.value.current_status == "completing"

    def test_tuple_of_expected_states(self, aws):
        from utils.dynamodb import update_upload_status

        table = _seed(status="completed")
        update_upload_status(
            TABLE,
            UPLOAD_ID,
            "completed",
            TENANT,
            expected_status=("completing", "completed"),
            registrationStatus="registered",
        )
        assert _status(table) == "completed"

    def test_unconditional_update_is_unchanged(self, aws):
        from utils.dynamodb import update_upload_status

        table = _seed(status="completed")
        update_upload_status(TABLE, UPLOAD_ID, "aborted", TENANT)  # no expected_status
        assert _status(table) == "aborted"


def _ctx():
    return SimpleNamespace(user_id=USER, tenant_id=TENANT)


def _read(response):
    body = getattr(response, "body", response)
    return getattr(response, "status_code", 200), json.loads(body) if isinstance(
        body, str
    ) else body


class TestAbortHandler:
    def test_abort_of_a_completed_upload_is_409_and_leaves_it_completed(self, aws):
        from api import handler as mod

        table = _seed(status="completed")
        body = SimpleNamespace(upload_id=UPLOAD_ID)
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: body,
            get_current_context=_ctx,
            abort_multipart_upload=lambda *a, **k: pytest.fail("S3 must not be touched"),
        ):
            status, payload = _read(mod.abort_upload())

        assert status == 409
        assert payload["error"]["code"] == "CONFLICT"
        assert _status(table) == "completed"

    def test_abort_of_an_already_aborted_upload_is_idempotent(self, aws):
        from api import handler as mod

        table = _seed(status="aborted")
        body = SimpleNamespace(upload_id=UPLOAD_ID)
        with patch.multiple(
            mod, parse_request_body=lambda *_a, **_k: body, get_current_context=_ctx
        ):
            status, _ = _read(mod.abort_upload())

        assert status == 200
        assert _status(table) == "aborted"

    def test_abort_of_a_pending_upload_claims_then_aborts(self, aws):
        from api import handler as mod

        table = _seed(isMultipart=True, s3UploadId="mpu-1")
        seen: list[str] = []
        body = SimpleNamespace(upload_id=UPLOAD_ID)

        def _abort_mpu(*_a, **_k):
            seen.append(_status(table))  # the claim must already be on disk

        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: body,
            get_current_context=_ctx,
            abort_multipart_upload=_abort_mpu,
        ):
            status, _ = _read(mod.abort_upload())

        assert status == 200
        assert seen == ["aborting"]
        assert _status(table) == "aborted"


class TestCompleteHandler:
    def _run_complete(self, mod, *, head):
        body = SimpleNamespace(
            upload_id=UPLOAD_ID, s3_key=KEY, is_multipart=False, parts=None, e_tag="etag"
        )
        with patch.multiple(
            mod,
            parse_request_body=lambda *_a, **_k: body,
            get_current_context=_ctx,
            head_object=lambda *_a, **_k: head,
            delete_object=lambda *_a, **_k: None,
            put_object_tags=lambda *a, **k: None,
            register_uploaded_asset=lambda *a, **k: (None, "disabled"),
        ):
            return _read(mod.complete_upload())

    def test_complete_racing_an_abort_that_already_claimed_is_409(self, aws):
        """The abort won the claim after our 'pending' read: complete must not
        touch S3 and must leave the session in the abort's hands."""
        from api import handler as mod

        table = _seed()
        real_get = mod.get_upload_session

        def _read_then_lose(*a, **k):
            session = real_get(*a, **k)
            table.update_item(
                Key={"PK": f"TENANT#{TENANT}#UPLOAD#{UPLOAD_ID}", "SK": "METADATA"},
                UpdateExpression="SET #s = :s",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={":s": "aborting"},
            )
            return session

        with patch.object(mod, "get_upload_session", side_effect=_read_then_lose):
            status, payload = self._run_complete(
                mod, head={"eTag": "etag", "contentLength": 10, "contentType": "video/mp4"}
            )

        assert status == 409
        assert payload["error"]["code"] == "CONFLICT"
        assert _status(table) == "aborting"

    def test_complete_claims_then_completes(self, aws):
        from api import handler as mod

        table = _seed()
        status, _ = self._run_complete(
            mod, head={"eTag": "etag", "contentLength": 10, "contentType": "video/mp4"}
        )
        assert status == 200
        assert _status(table) == "completed"

    def test_missing_object_releases_the_claim(self, aws):
        from api import handler as mod

        table = _seed()
        status, payload = self._run_complete(mod, head=None)
        assert status == 404
        assert payload["error"]["code"] == "S3_NOT_FOUND"
        assert _status(table) == "pending"
