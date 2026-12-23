"""Index erasure job — paged, checkpointed, idempotent.

Against moto DynamoDB with a recording fake for Rekognition, because the properties
that matter are about state across invocations:

* every identity homed in the index loses its vectors and rows and keeps its entity;
* the walk resumes from the checkpoint after a budget yield, deleting nothing twice;
* the registry row goes LAST and gives the cap slot back;
* a completed job returns its record without touching anything;
* the default index is refused unless the caller is the tenant-deletion path, which
  erases customs first and acks with ``TenantDataErased(domain="entities")``.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import boto3  # noqa: E402
import pytest  # noqa: E402
from infra import identity_repository as repo_module  # noqa: E402
from infra.identity_repository import IdentityRepository  # noqa: E402
from moto import mock_aws  # noqa: E402
from workers.erasure import index_erasure  # noqa: E402

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import seed_core

TABLE = "test-entities-table"
TENANT = "tenant-1"
PREFIX, ENV = "mlake", "dev"
BY = {"principal": "admin", "principal_type": "user"}


class FakeRekognition:
    def __init__(self):
        self.deleted_faces: list[tuple[str, list[str]]] = []
        self.deleted_collections: list[str] = []

    def delete_faces(self, *, CollectionId, FaceIds):  # noqa: N803
        self.deleted_faces.append((CollectionId, list(FaceIds)))
        return {"DeletedFaces": list(FaceIds)}

    def delete_collection(self, *, CollectionId):  # noqa: N803
        self.deleted_collections.append(CollectionId)
        return {"StatusCode": 200}


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE)
    monkeypatch.setenv("RESOURCE_PREFIX", PREFIX)
    monkeypatch.setenv("ENVIRONMENT", ENV)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    with mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        monkeypatch.setattr(repo_module, "_resource", None)
        monkeypatch.setattr(repo_module, "_dynamodb_client", None)
        rek = FakeRekognition()
        monkeypatch.setattr(index_erasure.clients, "_rekognition", lambda: rek)
        yield IdentityRepository(), rek


def _default_id():
    from domain.face_collection import build_tenant_collection_id

    return build_tenant_collection_id(PREFIX, ENV, TENANT)


def _custom_id(slug="alpha"):
    from domain.face_collection import build_custom_collection_id

    return build_custom_collection_id(PREFIX, ENV, TENANT, slug)


def _seed(repo, *, custom_identities=7, default_identities=2):
    """A default index and one custom index, each with some enrolled identities."""
    default_id, custom_id = _default_id(), _custom_id()
    repo.claim_collection(TENANT, default_id)
    repo.activate_collection(TENANT, default_id, face_model_version="7.0", arn="d")
    repo.claim_custom_collection(
        TENANT,
        custom_id,
        default_collection_id=default_id,
        index_slug="alpha",
        display_name="Alpha",
        searchable=True,
        created_by=BY,
        max_custom=10,
    )
    repo.activate_collection(TENANT, custom_id, face_model_version="7.0", arn="c")
    repo.set_type_routes(TENANT, custom_id, ["mascot"])

    def attach(entity_id, cid, n):
        seed_core(TABLE, TENANT, entity_id)
        for i in range(n):
            repo.attach_face(
                TENANT,
                entity_id,
                face_id=f"{entity_id}-f{i}",
                collection_id=cid,
                face_model_version="7.0",
                source_asset_id="a",
                source_representation_id="r",
                frame_time_ms=0,
                bounding_box={},
                crop_key="k",
                attached_by=BY,
                authorized_by={"review_id": "rev"},
                ctx=make_test_ctx(),
            )

    for i in range(custom_identities):
        attach(f"c-{i}", custom_id, 2)
    for i in range(default_identities):
        attach(f"d-{i}", default_id, 1)
    return default_id, custom_id


class TestEraseCustomIndex:
    def test_clears_every_identity_deletes_the_collection_and_returns_the_slot(self, env):
        repo, rek = env
        default_id, custom_id = _seed(repo)

        record = index_erasure.erase_index(TENANT, custom_id, BY)

        assert record["status"] == "completed"
        counts = record["step_counts"]
        assert counts["identities_cleared"] == 7
        assert counts["vectors_deleted"] == 14
        assert counts["face_rows_deleted"] == 14
        assert counts["collection_deleted"] == 1
        assert rek.deleted_collections == [custom_id]
        assert all(cid == custom_id for cid, _ in rek.deleted_faces)
        # Identities survive without vectors; the default index is untouched.
        assert repo.get_face_profile(TENANT, "c-0") is None
        assert repo.list_faces(TENANT, "c-0", include_deactivated=True) == []
        assert repo.get_face_profile(TENANT, "d-0")["face_count"] == 1
        # Registry row gone, cap slot back, routes gone.
        assert repo.get_collection(TENANT, custom_id) is None
        assert repo.get_collection(TENANT, default_id)["custom_index_count"] == 0
        assert repo.list_type_routes(TENANT) == {}

    def test_a_completed_job_is_a_no_op(self, env):
        repo, rek = env
        _default_id_, custom_id = _seed(repo, custom_identities=1)
        index_erasure.erase_index(TENANT, custom_id, BY)
        before = list(rek.deleted_faces)
        record = index_erasure.erase_index(TENANT, custom_id, BY)
        assert record["status"] == "completed"
        assert rek.deleted_faces == before
        assert rek.deleted_collections == [custom_id]

    def test_the_default_index_is_refused(self, env):
        repo, _rek = env
        default_id, _custom = _seed(repo)
        with pytest.raises(ValueError, match="default"):
            index_erasure.erase_index(TENANT, default_id, BY)
        assert repo.get_collection(TENANT, default_id) is not None

    def test_a_missing_collection_is_still_a_completed_erasure(self, env):
        """Someone deleted the collection by hand: the rows are what we own."""
        from botocore.exceptions import ClientError

        repo, rek = env
        _d, custom_id = _seed(repo, custom_identities=1)

        def missing(**_):
            raise ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}},
                "DeleteCollection",
            )

        rek.delete_collection = missing
        record = index_erasure.erase_index(TENANT, custom_id, BY)
        assert record["status"] == "completed"
        assert record["step_counts"]["collection_deleted"] == 0
        assert repo.get_collection(TENANT, custom_id) is None


class TestResume:
    def test_yields_on_budget_and_resumes_from_the_checkpoint(self, env, monkeypatch):
        repo, rek = env
        _d, custom_id = _seed(repo, custom_identities=5)
        monkeypatch.setattr(index_erasure, "PAGE_SIZE", 2)

        # Budget: plenty for the first page, then "low" — the job must checkpoint and
        # hand off rather than start another page.
        budgets = iter([100_000, 1_000])
        reinvoked: list[dict] = []
        monkeypatch.setattr(index_erasure, "_reinvoke", lambda ev: reinvoked.append(ev))

        record = index_erasure.erase_index(
            TENANT,
            custom_id,
            BY,
            remaining_ms=lambda: next(budgets, 1_000),
            reinvoke_event={"collectionId": custom_id, "tenantId": TENANT},
        )
        assert record["status"] == "running"
        assert record["step_counts"]["identities_cleared"] == 2
        assert record.get("start_key") is not None
        assert reinvoked == [{"collectionId": custom_id, "tenantId": TENANT}]
        assert rek.deleted_collections == []
        assert repo.get_collection(TENANT, custom_id)["status"] == "active"  # not yet

        # The resumed invocation finishes; nothing already cleared is touched again.
        deleted_before = len(rek.deleted_faces)
        record = index_erasure.erase_index(TENANT, custom_id, BY)
        assert record["status"] == "completed"
        assert record["step_counts"]["identities_cleared"] == 5
        assert len(rek.deleted_faces) == deleted_before + 3
        assert rek.deleted_collections == [custom_id]


class TestTenantDeletion:
    def test_erases_customs_first_then_the_default(self, env):
        repo, rek = env
        default_id, custom_id = _seed(repo)
        records = index_erasure.erase_every_index(TENANT, {"type": "system"})
        assert [r["collection_id"] for r in records] == [custom_id, default_id]
        assert all(r["status"] == "completed" for r in records)
        assert rek.deleted_collections == [custom_id, default_id]
        assert repo.list_collections(TENANT) == []
        assert repo.get_face_profile(TENANT, "d-0") is None


class TestHandlerDispatch:
    @pytest.fixture
    def handler_module(self):
        from workers.erasure import handler as module

        return module

    @pytest.fixture
    def ctx(self):
        context = MagicMock()
        context.get_remaining_time_in_millis.return_value = 300_000
        context.function_name = "fn"
        context.memory_limit_in_mb = 128
        context.invoked_function_arn = "arn:aws:lambda:us-east-1:1:function:fn"
        context.aws_request_id = "r"
        return context

    def test_face_index_erasure_requested_routes_to_the_index_job(
        self, handler_module, ctx, monkeypatch
    ):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with patch.object(handler_module.index_erasure, "erase_index") as erase:
            erase.return_value = {"status": "completed", "step_counts": {"x": 1}}
            result = handler_module.handler(
                {
                    "detail-type": "FaceIndexErasureRequested",
                    "source": "media-lake.entities",
                    "detail": {
                        "tenant_id": TENANT,
                        "collection_id": "c-1",
                        "requested_by": {"principal": "a"},
                    },
                },
                ctx,
            )
        assert erase.call_args.args[:2] == (TENANT, "c-1")
        assert (
            erase.call_args.kwargs["reinvoke_event"]["detail-type"] == "FaceIndexErasureRequested"
        )
        assert result["collectionId"] == "c-1"

    def test_tenant_deletion_erases_everything_marks_deleted_and_acks(
        self, handler_module, ctx, monkeypatch
    ):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with (
            patch.object(handler_module.index_erasure, "erase_every_index") as erase_all,
            patch.object(handler_module, "_identity") as identity,
            patch.object(handler_module, "publish_event", create=True) as publish,
            patch.object(handler_module.voice_lifecycle, "purge_tenant") as purge_voice,
            # The face registry and the other identity proposals (person-faces).
            patch.object(handler_module.face_lifecycle, "purge_tenant", return_value={}),
            patch.object(handler_module.proposal_outbox, "close_all_open"),
            patch.object(handler_module, "_proposals"),
        ):
            purge_voice.return_value = {"voice_rows_deleted": 2}
            erase_all.return_value = [
                {
                    "status": "completed",
                    "step_counts": {"vectors_deleted": 3, "identities_cleared": 2},
                },
                {
                    "status": "completed",
                    "step_counts": {"vectors_deleted": 1, "identities_cleared": 1},
                },
            ]
            result = handler_module.handler(
                {
                    "detail-type": "TenantDeletionRequested",
                    "source": "media-lake.tenants",
                    "detail": {"tenant_id": "tnt_9"},
                },
                ctx,
            )
        identity.put_tenant_lifecycle.assert_called_once_with("tnt_9", "deleted")
        event = publish.call_args.args[0]
        assert event.detail_type == "TenantDataErased"
        assert event.domain == "entities"
        assert event.indexes_erased == 2
        assert event.vectors_deleted == 4
        assert result["identities_cleared"] == 3
        # The tenant's stored voiceprints are purged before the ack.
        purge_voice.assert_called_once_with(identity, "tnt_9")
        assert result["voice_rows_deleted"] == 2

    def test_an_incomplete_tenant_erasure_raises_and_does_not_ack(
        self, handler_module, ctx, monkeypatch
    ):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with (
            patch.object(handler_module.index_erasure, "erase_every_index") as erase_all,
            patch.object(handler_module, "_identity"),
            patch.object(handler_module, "publish_event", create=True) as publish,
            patch.object(handler_module.voice_lifecycle, "purge_tenant", return_value={}),
            patch.object(handler_module.face_lifecycle, "purge_tenant", return_value={}),
            patch.object(handler_module.proposal_outbox, "close_all_open"),
            patch.object(handler_module, "_proposals"),
        ):
            erase_all.return_value = [{"status": "running", "step_counts": {}}]
            with pytest.raises(RuntimeError, match="did not complete"):
                handler_module.handler(
                    {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "tnt_9"}},
                    ctx,
                )
        publish.assert_not_called()

    def test_entity_deleted_keeps_the_persons_voiceprints_until_the_purge(
        self, handler_module, ctx, monkeypatch
    ):
        """EntityDeleted means "moved to Trash", which a restore undoes: the voiceprints
        stay until the purge saga's VOICE step erases them."""
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with (
            patch.object(handler_module, "_identity") as identity,
            patch.object(handler_module.voice_lifecycle, "erase_entity") as erase_voice,
        ):
            erase_voice.return_value = {"voice_vectors_deleted": 2, "voice_rows_deleted": 2}
            result = handler_module.handler(
                {
                    "detail-type": "EntityDeleted",
                    "source": "media-lake.entities",
                    "detail": {"tenant_id": TENANT, "entity_id": "p-1"},
                },
                ctx,
            )
        erase_voice.assert_not_called()
        identity.assert_not_called()
        assert result == {"entityId": "p-1", "voice": "kept_until_purge"}

    def test_a_voiceprint_purge_request_purges_the_tenant(self, handler_module, ctx, monkeypatch):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with (
            patch.object(handler_module, "_identity") as identity,
            patch.object(handler_module.voice_lifecycle, "purge_tenant") as purge,
        ):
            purge.return_value = {"voice_rows_deleted": 4}
            result = handler_module.handler(
                {
                    "detail-type": "VoiceprintPurgeRequested",
                    "source": "media-lake.entities",
                    "detail": {"tenant_id": TENANT},
                },
                ctx,
            )
        purge.assert_called_once_with(identity, TENANT)
        assert result["voice_rows_deleted"] == 4

    def test_the_default_tenant_is_refused(self, handler_module, ctx, monkeypatch):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with patch.object(handler_module.index_erasure, "erase_every_index") as erase_all:
            result = handler_module.handler(
                {"detail-type": "TenantDeletionRequested", "detail": {"tenant_id": "default"}}, ctx
            )
        erase_all.assert_not_called()
        assert result["status"] == "refused"

    def test_the_per_entity_shape_still_works(self, handler_module, ctx, monkeypatch):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with patch.object(handler_module, "erase_identity") as erase:
            erase.return_value = {"status": "completed", "completed_steps": [], "step_counts": {}}
            result = handler_module.handler({"entityId": "e-1", "tenantId": TENANT}, ctx)
        erase.assert_called_once()
        assert result["entityId"] == "e-1"


class TestVoiceRegistryErasure:
    """a permanently deleted asset leaves the registry; erasure reaches the
    live hours of the person's voice clusters."""

    @pytest.fixture
    def handler_module(self):
        from workers.erasure import handler as module

        return module

    @pytest.fixture
    def ctx(self):
        context = MagicMock()
        context.get_remaining_time_in_millis.return_value = 300_000
        context.function_name = "fn"
        context.memory_limit_in_mb = 128
        context.invoked_function_arn = "arn:aws:lambda:us-east-1:1:function:fn"
        context.aws_request_id = "r"
        return context

    def test_asset_permanently_deleted_purges_the_assets_hour_speakers(
        self, handler_module, ctx, monkeypatch
    ):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with (
            patch.object(handler_module.voice_lifecycle, "purge_asset") as purge,
            # The face registry purges the asset too (person-faces).
            patch.object(handler_module.face_lifecycle, "purge_asset", return_value={}) as faces,
        ):
            purge.return_value = {"voice_hour_speakers_purged": 3}
            result = handler_module.handler(
                {
                    "detail-type": "AssetPermanentlyDeleted",
                    "source": "media-lake.assets",
                    "detail": {"tenant_id": TENANT, "asset_id": "hour-1"},
                },
                ctx,
            )
        purge.assert_called_once_with(TENANT, "hour-1")
        faces.assert_called_once_with(TENANT, "hour-1")
        assert result["voice_hour_speakers_purged"] == 3

    def test_asset_permanently_deleted_without_ids_is_refused(
        self, handler_module, ctx, monkeypatch
    ):
        monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "test")
        with pytest.raises(ValueError, match="AssetPermanentlyDeleted"):
            handler_module.handler(
                {"detail-type": "AssetPermanentlyDeleted", "detail": {"tenant_id": TENANT}}, ctx
            )

    def test_the_plan_includes_the_live_hours_of_the_persons_voice_clusters(
        self, handler_module, monkeypatch
    ):
        identity = MagicMock()
        identity.list_faces.return_value = []
        identity.get_face_profile.return_value = None
        identity.list_contributions.return_value = [{"asset_id": "vod-1", "run_id": "r-1"}]
        identity.list_orphan_faces.return_value = []
        monkeypatch.setattr(handler_module, "_identity", identity)
        monkeypatch.setattr(
            handler_module.voice_lifecycle,
            "person_voice_assets",
            lambda tenant, person: {"hour-7", "src-7"},
        )
        # The person's face-cluster registry assets (person-faces): none here.
        monkeypatch.setattr(
            handler_module.face_lifecycle, "person_face_assets", lambda tenant, person: set()
        )
        plan = handler_module._enumerate(TENANT, "p-1")
        assert plan.asset_ids == ["hour-7", "src-7", "vod-1"]
