"""ATTACHES_TO edge metadata validation + cross-asset representation guard.

The attachment family (media-type & asset-service-events migration) carries typed
metadata: an ``ATTACHES_TO`` edge names an ``attachmentRole`` and, optionally, a
timeline ``synchronization`` that MUST point at a representation on the TARGET
asset. These tests pin both the request-shape validation and the domain guard.
"""

from __future__ import annotations

import boto3
import pytest
from domain.models import AttachesToMetadata, AttachmentRole, CreateRelationshipRequest
from domain.relationship_service import add_relationship
from infra.repositories import AssetRepository
from moto import mock_aws
from pydantic import ValidationError

TENANT = "t-attach"


class TestAttachesToMetadataModel:
    def test_minimal_valid_metadata_needs_only_a_role(self) -> None:
        m = AttachesToMetadata.model_validate({"attachmentRole": "captions"})
        assert m.attachment_role is AttachmentRole.CAPTIONS
        # Defaults land without being supplied.
        assert m.presentation.visible_on_target is True
        assert m.search.contributes_evidence is True
        assert m.state == "active"

    def test_camelcase_wire_fields_parse(self) -> None:
        m = AttachesToMetadata.model_validate(
            {
                "attachmentRole": "subtitles",
                "language": "es-419",
                "search": {"contributesEvidence": False, "defaultResultTarget": "none"},
                "presentation": {"visibleOnTarget": False, "section": "timed_text"},
            }
        )
        assert m.search.contributes_evidence is False
        assert m.search.default_result_target == "none"
        assert m.presentation.section == "timed_text"

    def test_model_dump_yields_snake_case_for_storage(self) -> None:
        m = AttachesToMetadata.model_validate({"attachmentRole": "captions"})
        dumped = m.model_dump()
        assert "attachment_role" in dumped
        assert dumped["search"]["contributes_evidence"] is True

    def test_missing_role_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AttachesToMetadata.model_validate({"language": "en-US"})

    def test_unknown_role_is_rejected(self) -> None:
        with pytest.raises(ValidationError):
            AttachesToMetadata.model_validate({"attachmentRole": "not_a_role"})


class TestCreateRelationshipRequestValidation:
    def test_attaches_to_requires_valid_metadata(self) -> None:
        with pytest.raises(ValidationError):
            CreateRelationshipRequest.model_validate(
                {"targetAssetId": "a2", "type": "ATTACHES_TO", "metadata": {}}
            )

    def test_attaches_to_with_role_is_accepted(self) -> None:
        req = CreateRelationshipRequest.model_validate(
            {
                "targetAssetId": "a2",
                "type": "ATTACHES_TO",
                "metadata": {"attachmentRole": "captions", "language": "en-US"},
            }
        )
        assert req.type.value == "ATTACHES_TO"

    def test_non_attachment_edges_keep_free_metadata(self) -> None:
        # GROUPED_WITH carries no behaviour a typo could break — metadata is free.
        req = CreateRelationshipRequest.model_validate(
            {"targetAssetId": "a2", "type": "GROUPED_WITH", "metadata": {"anything": 1}}
        )
        assert req.metadata == {"anything": 1}


@pytest.fixture
def repo():
    with mock_aws():
        # Inside the mock, like every repository fixture here: the conftest loads the API
        # handler at import, whose route modules build their repositories — and with them
        # the module's cached DynamoDB resource — OUTSIDE any mock. Which test a worker
        # runs first then decides whether this one talks to moto or to real AWS.
        import infra.repositories as _repo_mod

        _repo_mod._dynamodb = None
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="assets-attach",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
                {"AttributeName": "GSI1PK", "AttributeType": "S"},
                {"AttributeName": "GSI1SK", "AttributeType": "S"},
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "GSI1",
                    "KeySchema": [
                        {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                        {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        table.wait_until_exists()
        yield AssetRepository("assets-attach")


class TestCrossAssetRepresentationGuard:
    def _seed_asset(self, repo, asset_id: str) -> None:
        repo.put_meta_core(
            TENANT,
            asset_id,
            {"asset_id": asset_id, "tenant_id": TENANT, "title": asset_id, "asset_type": "video"},
        )

    def test_sync_targeting_a_representation_not_on_target_is_refused(self, repo) -> None:
        self._seed_asset(repo, "caption-asset")
        self._seed_asset(repo, "video-asset")
        with pytest.raises(ValueError, match="does not belong to target asset"):
            add_relationship(
                repo,
                tenant_id=TENANT,
                source_asset_id="caption-asset",
                target_asset_id="video-asset",
                edge_type="ATTACHES_TO",
                metadata={
                    "attachment_role": "captions",
                    "synchronization": {"target_representation_id": "rep-not-here"},
                },
                user_id="u1",
            )

    def test_attaches_to_without_sync_is_allowed(self, repo) -> None:
        self._seed_asset(repo, "memo")
        self._seed_asset(repo, "video-asset")
        rel = add_relationship(
            repo,
            tenant_id=TENANT,
            source_asset_id="memo",
            target_asset_id="video-asset",
            edge_type="ATTACHES_TO",
            metadata={"attachment_role": "rights_document"},
            user_id="u1",
        )
        assert rel["edge_type"] == "ATTACHES_TO"
