"""Route tests for PUT/DELETE /entities/{id}/key-art/{slot} (presentation art).

The curated-poster write. What matters here is not the happy path but the
boundaries: a type that cannot carry art, a slot that does not exist, a pipeline
trying to overwrite a curator's choice, an attributed image with no credit, and
the supersede bookkeeping that decides whether the previous object is ever
reclaimed.

"""

import base64
import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("DISPLAY_BUCKET", "ml2-dev-display-1234567-us-east-1")


def _event(method: str, path: str, *, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _png(width: int = 800, height: int = 1200) -> bytes:
    """A PNG whose IHDR carries real dimensions (display_art reads the header)."""
    return (
        b"\x89PNG\r\n\x1a\n"
        + (13).to_bytes(4, "big")
        + b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
        + b"\x08\x06\x00\x00\x00"
        + b"\x00" * 64
    )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _entity(entity_type: str = "person") -> dict:
    return {
        "entity_id": "e-1",
        "entity_type_id": entity_type,
        "name": "Ada",
        "status": "active",
    }


def _person_type() -> dict:
    return {
        "entity_type_id": "person",
        "source_schema_id": "sch-system-entity-person",
        "thumbnail_field": "keyArt",
    }


def _stored(
    key: str = "tenant/tenant-1/entity/e-1/poster/abc123.png",
    *,
    width: int = 800,
    height: int = 1200,
) -> MagicMock:
    stored = MagicMock()
    stored.key = key
    stored.media_path = f"/media/display/{key}"
    stored.content_hash = "abc123" + "0" * 58
    stored.content_type = "image/png"
    stored.size_bytes = 1024
    stored.width = width
    stored.height = height
    return stored


def _patch_result(ok: bool = True) -> MagicMock:
    result = MagicMock()
    result.ok = ok
    result.updated_namespaces = ["sch-system-entity-person"]
    result.non_versioned_namespaces = []
    result.created_versions = {"sch-system-entity-person": 1}
    result.compliance_status = MagicMock(value="compliant")
    result.validation_errors = []
    result.results = []
    result.updated_entity = _entity()
    return result


class _Harness:
    """The set of seams every test patches, so each test names only its own subject."""

    def __init__(self, stack):
        self.ctx = stack.enter_context(patch("routes.key_art.get_current_context"))
        self.repo = stack.enter_context(patch("routes.key_art._repository"))
        self.art_repo = stack.enter_context(patch("routes.key_art._art_repository"))
        self.verifier = stack.enter_context(patch("routes.key_art._execution_verifier"))
        self.store = stack.enter_context(patch("routes.key_art.store_art"))
        self.mark = stack.enter_context(patch("routes.key_art.mark_superseded"))
        self.clear = stack.enter_context(patch("routes.key_art.clear_superseded"))
        self.patch_metadata = stack.enter_context(patch("routes.key_art.apply_metadata_patch"))
        self.grants = stack.enter_context(patch("routes.key_art.resolve_effective_grants"))
        self.assert_grant = stack.enter_context(patch("routes.key_art.assert_write_grant"))
        self.publish = stack.enter_context(patch("routes.key_art.publish_event", create=True))

        self.ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        self.repo.get.return_value = _entity()
        self.repo.list_entity_types.return_value = [_person_type()]
        self.art_repo.get.return_value = None
        self.art_repo.stage_put.side_effect = self._echo_row
        self.store.return_value = _stored()
        self.patch_metadata.side_effect = self._commit_like_the_service
        self.patch_result = _patch_result()

    def _commit_like_the_service(self, *_args, **kwargs):
        """``apply_metadata_patch``: a result that is ok runs ``extend`` on the write
        it commits, so the art rows ride the metadata transaction; one that is not
        ok never reaches the commit."""
        result = self.patch_result
        if result.ok and kwargs.get("extend") is not None:
            kwargs["extend"](MagicMock(name="EntityWrite"))
        return result

    @staticmethod
    def _echo_row(_write, tenant_id, entity_id, slot, **kwargs):
        return {
            "PK": f"TENANT#{tenant_id}",
            "SK": f"EART#{entity_id}#{slot}",
            "entity_id": entity_id,
            "slot": slot,
            "media_path": kwargs["media_path"],
            "object_key": kwargs["object_key"],
            "content_type": kwargs["content_type"],
            "content_hash": kwargs["content_hash"],
            "size_bytes": kwargs["size_bytes"],
            "width": kwargs["width"],
            "height": kwargs["height"],
            "origin": kwargs["origin"],
            "created_at": "2026-01-01T00:00:00+00:00",
            "created_by": kwargs["created_by"],
            "source_asset_id": kwargs.get("source_asset_id"),
            "attribution": kwargs.get("attribution"),
            "crop": kwargs.get("crop"),
        }


@pytest.fixture
def harness():
    from contextlib import ExitStack

    with ExitStack() as stack:
        yield _Harness(stack)


def _put(body: dict, slot: str = "poster", lambda_context=None):
    from api.handler import handler

    return handler(_event("PUT", f"/entities/e-1/key-art/{slot}", body=body), lambda_context)


class TestWriteKeyArt:
    def test_stores_art_and_writes_the_path_into_the_type_s_key_art_field(
        self, harness, lambda_context
    ):
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["art"]["mediaPath"].startswith("/media/display/")
        assert data["art"]["aspect"] == "2:3"
        # The slot's reserved shape AND the stored pixels' real shape, stated
        # separately — see `_art_view`. The fixture PNG is 800x1200, which is 2:3,
        # so these agree here; `TestAspectContract` covers the case where they do not.
        assert data["art"]["imageAspect"] == "2:3"
        assert data["art"]["origin"] == "human"

        # The governed metadata write targets the TYPE's namespace and field, not a
        # guessed name — read and write have to agree or the poster never renders.
        patch_kwargs = harness.patch_metadata.call_args.kwargs
        assert patch_kwargs["patch"] == {
            "sch-system-entity-person": {
                "keyArt": "/media/display/" + harness.store.return_value.key
            }
        }

    def test_commits_a_metadata_event_so_the_indexer_refreshes_the_card(
        self, harness, lambda_context
    ):
        _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        builder = harness.patch_metadata.call_args.kwargs["events_for"]
        events = builder(
            {
                "namespace": "sch-system-entity-person",
                "version": 2,
                "state": "production",
                "versioned": True,
            }
        )
        assert [e.detail_type for e in events] == ["EntityMetadataUpdated"], (
            "without the event the search doc keeps the old key_art_thumbnail and the "
            "card disagrees with the detail page"
        )
        assert builder({"namespace": "n", "state": "candidate"}) == []

    def test_forwards_the_governed_write_outcome(self, harness, lambda_context):
        """A parked write must be distinguishable from an applied one.

        A namespace in ``review`` write mode stores the art but does NOT move the
        production mirror, so the poster is unchanged. Returning a bare 200 would
        tell the caller the opposite of the truth — the same defect the old
        client-side picker had and had fixed. The client reads ``results[].state``.
        """
        result = _patch_result()
        result.results = [{"namespace": "sch-system-entity-person", "state": "candidate"}]
        harness.patch_result = result

        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)

        data = json.loads(response["body"])["data"]
        assert data["results"] == [{"namespace": "sch-system-entity-person", "state": "candidate"}]
        assert data["complianceStatus"] == "compliant"
        # The art itself IS stored — only the field write was parked.
        assert data["art"]["mediaPath"].startswith("/media/display/")

    def test_records_provenance_including_crop_and_source_asset(self, harness, lambda_context):
        _put(
            {
                "imageBase64": _b64(_png()),
                "crop": {"x": 10, "y": 20, "width": 400, "height": 600},
                "sourceAssetId": "a-7",
            },
            lambda_context=lambda_context,
        )
        kwargs = harness.art_repo.stage_put.call_args.kwargs
        assert kwargs["crop"] == {"x": 10, "y": 20, "width": 400, "height": 600}
        assert kwargs["source_asset_id"] == "a-7"
        assert kwargs["origin"] == "human"

    def test_unknown_slot_is_refused(self, harness, lambda_context):
        response = _put({"imageBase64": _b64(_png())}, slot="hero", lambda_context=lambda_context)
        assert response["statusCode"] == 400
        assert not harness.store.called

    def test_missing_entity_is_404(self, harness, lambda_context):
        harness.repo.get.return_value = None
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == 404
        assert not harness.store.called

    def test_type_without_a_key_art_field_is_422(self, harness, lambda_context):
        """A type imported as a V2 block carries no thumbnail_field.

        That is a real state, not a transient failure, so it gets a 422 naming the
        type rather than a retryable error.
        """
        harness.repo.list_entity_types.return_value = [
            {"entity_type_id": "person", "source_schema_id": "sch-x", "thumbnail_field": None}
        ]
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == 422
        assert json.loads(response["body"])["error"]["code"] == "ENTITY_ART_UNSUPPORTED"
        assert not harness.store.called

    def test_bad_base64_is_refused_before_storage(self, harness, lambda_context):
        response = _put({"imageBase64": "not base64 at all!!"}, lambda_context=lambda_context)
        assert response["statusCode"] == 400
        assert not harness.store.called

    def test_svg_is_refused_by_the_shared_ingest_policy(self, harness, lambda_context):
        """The route delegates format policy; this asserts it is actually reached."""
        from shared_utilities.display_art import store_art as real_store_art

        harness.store.side_effect = real_store_art
        svg = b'<svg xmlns="http://www.w3.org/2000/svg"><script>x()</script></svg>'
        response = _put({"imageBase64": _b64(svg)}, lambda_context=lambda_context)
        assert response["statusCode"] == 400
        assert not harness.patch_metadata.called


class TestHumanPrecedence:
    def _as_pipeline(self, harness):
        harness.verifier.verify.return_value = MagicMock(verified=True, production_eligible=True)

    def test_pipeline_may_fill_an_empty_slot(self, harness, lambda_context):
        self._as_pipeline(harness)
        harness.art_repo.get.return_value = None
        response = _put(
            {"imageBase64": _b64(_png()), "createdByRunId": "run-1"},
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 200
        assert harness.art_repo.stage_put.call_args.kwargs["origin"] == "pipeline"

    def test_pipeline_may_not_replace_human_chosen_art(self, harness, lambda_context):
        """The single worst thing this feature could do is overwrite a curator."""
        self._as_pipeline(harness)
        harness.art_repo.get.return_value = {
            "origin": "human",
            "object_key": "tenant/tenant-1/entity/e-1/poster/old.png",
            "media_path": "/media/display/tenant/tenant-1/entity/e-1/poster/old.png",
        }
        response = _put(
            {"imageBase64": _b64(_png()), "createdByRunId": "run-1"},
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 409
        assert json.loads(response["body"])["error"]["code"] == "ENTITY_ART_HUMAN_CHOICE"
        assert not harness.store.called, "a refused write must store nothing"
        assert not harness.mark.called, "and must not touch the existing object"

    def test_pipeline_may_replace_its_own_earlier_art(self, harness, lambda_context):
        self._as_pipeline(harness)
        harness.art_repo.get.return_value = {
            "origin": "pipeline",
            "object_key": "tenant/tenant-1/entity/e-1/poster/old.png",
        }
        response = _put(
            {"imageBase64": _b64(_png()), "createdByRunId": "run-1"},
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 200

    def test_human_may_replace_pipeline_art(self, harness, lambda_context):
        harness.art_repo.get.return_value = {
            "origin": "pipeline",
            "object_key": "tenant/tenant-1/entity/e-1/poster/old.png",
        }
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == 200
        assert harness.art_repo.stage_put.call_args.kwargs["origin"] == "human"

    def test_a_test_or_draft_run_is_refused(self, harness, lambda_context):
        harness.verifier.verify.return_value = MagicMock(verified=True, production_eligible=False)
        response = _put(
            {"imageBase64": _b64(_png()), "createdByRunId": "run-draft"},
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 403
        assert not harness.store.called


class TestAttribution:
    def test_attributed_art_without_credit_is_refused(self, harness, lambda_context):
        """Art that cannot be credited must never reach a screen.

        Enforcing it here rather than in the UI means every attributed image on
        every surface has a complete credit available.
        """
        response = _put(
            {
                "imageBase64": _b64(_png()),
                "attribution": {"attributionRequired": True, "creatorName": "A. Photographer"},
            },
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 400
        assert not harness.store.called

    def test_complete_attribution_is_stored(self, harness, lambda_context):
        response = _put(
            {
                "imageBase64": _b64(_png()),
                "attribution": {
                    "attributionRequired": True,
                    "creatorName": "A. Photographer",
                    "licenseCode": "CC-BY-4.0",
                    "licenseUrl": "https://creativecommons.org/licenses/by/4.0/",
                    "sourcePageUrl": "https://commons.wikimedia.org/wiki/File:X.jpg",
                    "modifications": ["cropped"],
                },
            },
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 200
        stored = harness.art_repo.stage_put.call_args.kwargs["attribution"]
        assert stored["licenseCode"] == "CC-BY-4.0"
        assert stored["modifications"] == ["cropped"]
        assert json.loads(response["body"])["data"]["art"]["attribution"]["creatorName"]

    def test_provenance_fields_are_stored_and_returned(self, harness, lambda_context):
        """What the person-image report calls the durable provenance record.

        Written by the resolve-person-portrait pipeline node; absent on a human
        upload. Round-tripped because a record that is accepted but not returned is
        useless to the revalidation and takedown it exists for.
        """
        provenance = {
            "provider": "loc",
            "providerAssetId": "http://www.loc.gov/item/2004672085/",
            "subjectId": "wikidata:Q215562",
            "rightsCheckedAt": "2026-09-24T06:00:00Z",
            "rightsVerification": "first-party",
            "rightsStatement": "No known restrictions on publication.",
        }
        response = _put(
            {
                "imageBase64": _b64(_png()),
                "attribution": {"licenseCode": "no-known-copyright", **provenance},
            },
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 200, response["body"]
        stored = harness.art_repo.stage_put.call_args.kwargs["attribution"]
        for key, value in provenance.items():
            assert stored[key] == value, key
        returned = json.loads(response["body"])["data"]["art"]["attribution"]
        assert returned["subjectId"] == "wikidata:Q215562"

    def test_provenance_is_optional(self, harness, lambda_context):
        response = _put(
            {"imageBase64": _b64(_png()), "attribution": {"licenseCode": "pd"}},
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 200, response["body"]
        assert "provider" not in harness.art_repo.stage_put.call_args.kwargs["attribution"]

    def test_an_unknown_attribution_field_is_still_refused(self, harness, lambda_context):
        """Adding six fields must not have loosened ``extra="forbid"``."""
        response = _put(
            {"imageBase64": _b64(_png()), "attribution": {"licenseCode": "pd", "origin": "human"}},
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 400
        assert not harness.store.called

    def test_provenance_lengths_are_bounded(self, harness, lambda_context):
        response = _put(
            {
                "imageBase64": _b64(_png()),
                "attribution": {"licenseCode": "pd", "rightsStatement": "x" * 501},
            },
            lambda_context=lambda_context,
        )
        assert response["statusCode"] == 400
        assert not harness.store.called

    def test_unattributed_art_needs_no_credit(self, harness, lambda_context):
        """A user's own upload needs no credit line — they hold the rights."""
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == 200
        assert harness.art_repo.stage_put.call_args.kwargs["attribution"] is None


class TestSupersedeBookkeeping:
    def test_previous_object_is_tagged_after_the_write_succeeds(self, harness, lambda_context):
        harness.art_repo.get.return_value = {
            "origin": "human",
            "object_key": "tenant/tenant-1/entity/e-1/poster/old.png",
        }
        _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert harness.mark.call_args.kwargs["key"] == ("tenant/tenant-1/entity/e-1/poster/old.png")

    def test_re_selecting_the_same_bytes_does_not_tag_the_current_object(
        self, harness, lambda_context
    ):
        """Identical bytes yield the same content-addressed key.

        Tagging it would schedule the art we just pointed at for deletion.
        """
        same_key = harness.store.return_value.key
        harness.art_repo.get.return_value = {"origin": "human", "object_key": same_key}
        _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert not harness.mark.called

    def test_a_previously_superseded_object_is_untagged_when_chosen_again(
        self, harness, lambda_context
    ):
        _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert harness.clear.call_args.kwargs["key"] == harness.store.return_value.key

    def test_a_failed_metadata_write_abandons_the_orphan(self, harness, lambda_context):
        """The bytes are already stored when the governed write fails.

        Nothing will ever reference that object, and the lifecycle rule only
        expires what is tagged — so an untagged orphan would live forever.
        """
        harness.patch_result = _patch_result(ok=False)
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == 422
        assert harness.mark.call_args.kwargs["key"] == harness.store.return_value.key

    def test_a_failed_validation_stages_no_art_row(self, harness, lambda_context):
        """The art rows ride the metadata transaction, so a write the service
        rejects never reaches them (no active art row after a failure)."""
        harness.patch_result = _patch_result(ok=False)
        _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert not harness.art_repo.stage_put.called
        assert not harness.art_repo.put.called

    def test_the_art_rows_are_handed_to_the_metadata_transaction(self, harness, lambda_context):
        _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert callable(harness.patch_metadata.call_args.kwargs["extend"])
        harness.art_repo.stage_put.assert_called_once()
        assert not harness.art_repo.put.called

    def test_a_refused_transaction_abandons_the_object_and_keeps_its_error(
        self, harness, lambda_context
    ):
        from domain.write_errors import ENTITY_TRASHED, EntityWriteError

        harness.patch_metadata.side_effect = EntityWriteError(ENTITY_TRASHED, "e-1")
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == 409
        assert json.loads(response["body"])["error"]["code"] == "ENTITY_TRASHED"
        assert harness.mark.call_args.kwargs["key"] == harness.store.return_value.key
        assert not harness.art_repo.stage_put.called

    @pytest.mark.parametrize(
        ("code", "status"),
        [
            ("METADATA_NAMESPACE_NOT_GOVERNED", 422),
            ("METADATA_NAMESPACE_NO_USABLE_MAJOR", 422),
            ("SCHEMA_UNAVAILABLE", 503),
        ],
    )
    def test_a_namespace_refusal_abandons_the_object_and_keeps_its_error(
        self, harness, lambda_context, code, status
    ):
        from shared_utilities.namespace_governance import (
            NamespaceNotGoverned,
            NamespaceNoUsableMajor,
        )
        from shared_utilities.schema_client import SchemaUnavailableError

        harness.patch_metadata.side_effect = {
            "METADATA_NAMESPACE_NOT_GOVERNED": NamespaceNotGoverned("person-core"),
            "METADATA_NAMESPACE_NO_USABLE_MAJOR": NamespaceNoUsableMajor("person-core"),
            "SCHEMA_UNAVAILABLE": SchemaUnavailableError("down"),
        }[code]
        response = _put({"imageBase64": _b64(_png())}, lambda_context=lambda_context)
        assert response["statusCode"] == status
        assert json.loads(response["body"])["error"]["code"] == code
        assert harness.mark.call_args.kwargs["key"] == harness.store.return_value.key
        assert not harness.art_repo.stage_put.called


class TestReadRoutes:
    def test_get_returns_every_slot_with_its_credit(self, harness, lambda_context):
        from api.handler import handler

        harness.art_repo.list_for_entity.return_value = [
            harness._echo_row(
                None,
                "tenant-1",
                "e-1",
                "poster",
                object_key="k1",
                media_path="/media/display/k1",
                content_type="image/webp",
                content_hash="h" * 64,
                size_bytes=10,
                width=800,
                height=1200,
                origin="human",
                created_by="user-1",
                attribution={"creatorName": "A. Photographer", "licenseCode": "CC-BY-4.0"},
            )
        ]

        response = handler(_event("GET", "/entities/e-1/key-art"), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["slots"]["poster"]["attribution"]["licenseCode"] == "CC-BY-4.0"

    def test_credits_list_defaults_to_attributed_art_only(self, harness, lambda_context):
        """The page exists to honour credits, so unattributed art is noise there."""
        from api.handler import handler

        def row(slot: str, attribution: dict | None) -> dict:
            return harness._echo_row(
                None,
                "tenant-1",
                "e-1",
                slot,
                object_key=f"k-{slot}",
                media_path=f"/media/display/k-{slot}",
                content_type="image/webp",
                content_hash="h" * 64,
                size_bytes=10,
                width=800,
                height=1200,
                origin="human",
                created_by="user-1",
                attribution=attribution,
            )

        harness.art_repo.list_for_tenant.return_value = (
            [row("poster", {"creatorName": "A. Photographer"}), row("banner", None)],
            False,
        )

        response = handler(_event("GET", "/entities/art-credits"), lambda_context)

        data = json.loads(response["body"])["data"]
        assert data["total"] == 1
        assert data["items"][0]["slot"] == "poster"
        # The owner comes back too — a credit you cannot trace to what displays it
        # is not much use.
        assert data["items"][0]["entityId"] == "e-1"

    def test_credits_list_can_include_unattributed_art_for_an_audit(self, harness, lambda_context):
        from api.handler import handler

        harness.art_repo.list_for_tenant.return_value = (
            [
                harness._echo_row(
                    None,
                    "tenant-1",
                    "e-1",
                    "poster",
                    object_key="k1",
                    media_path="/media/display/k1",
                    content_type="image/webp",
                    content_hash="h" * 64,
                    size_bytes=10,
                    width=800,
                    height=1200,
                    origin="human",
                    created_by="user-1",
                )
            ],
            False,
        )

        event = _event("GET", "/entities/art-credits")
        event["queryStringParameters"] = {"attributedOnly": "false"}
        response = handler(event, lambda_context)

        assert json.loads(response["body"])["data"]["total"] == 1

    def test_the_literal_credits_path_is_not_swallowed_by_the_entity_matcher(
        self, harness, lambda_context
    ):
        """Route-order regression.

        ``/entities/<entity_id>`` is registered by ``get_entity``; if ``key_art``
        were imported after it, this request would look up an entity named
        "art-credits" and 404.
        """
        from api.handler import handler

        harness.art_repo.list_for_tenant.return_value = ([], False)
        response = handler(_event("GET", "/entities/art-credits"), lambda_context)

        assert response["statusCode"] == 200
        assert harness.art_repo.list_for_tenant.called
        assert not harness.repo.get.called

    def test_a_truncated_register_is_reported_as_truncated(self, harness, lambda_context):
        """``hasMore`` must reach the client.

        The read is bounded, so the register can be partial. Returning the page
        without saying so would present a truncated list as the complete set of
        licensed material the tenant displays — which is the one claim this surface
        exists to make correctly.
        """
        from api.handler import handler

        harness.art_repo.list_for_tenant.return_value = (
            [
                harness._echo_row(
                    None,
                    "tenant-1",
                    "e-1",
                    "poster",
                    object_key="k1",
                    media_path="/media/display/k1",
                    content_type="image/webp",
                    content_hash="h" * 64,
                    size_bytes=10,
                    width=800,
                    height=1200,
                    origin="human",
                    created_by="user-1",
                    attribution={"creatorName": "A. Photographer"},
                )
            ],
            True,
        )

        response = handler(_event("GET", "/entities/art-credits"), lambda_context)

        data = json.loads(response["body"])["data"]
        assert data["hasMore"] is True
        assert data["total"] == 1

    def test_a_complete_register_does_not_claim_truncation(self, harness, lambda_context):
        from api.handler import handler

        harness.art_repo.list_for_tenant.return_value = ([], False)
        response = handler(_event("GET", "/entities/art-credits"), lambda_context)

        assert json.loads(response["body"])["data"]["hasMore"] is False


class TestDeleteKeyArt:
    def _delete(self, lambda_context, slot: str = "poster"):
        from api.handler import handler

        return handler(_event("DELETE", f"/entities/e-1/key-art/{slot}"), lambda_context)

    def test_clears_the_field_drops_the_row_and_tags_the_object(self, harness, lambda_context):
        harness.art_repo.get.return_value = {
            "origin": "human",
            "object_key": "tenant/tenant-1/entity/e-1/poster/old.png",
        }
        response = self._delete(lambda_context)

        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["art"] is None
        # Empty string, not a removal: that is what every reader already treats as
        # "no key art".
        assert harness.patch_metadata.call_args.kwargs["patch"] == {
            "sch-system-entity-person": {"keyArt": ""}
        }
        harness.art_repo.stage_delete.assert_called_once()
        assert callable(harness.patch_metadata.call_args.kwargs["extend"])
        assert harness.mark.called

    def test_a_rejected_clear_keeps_the_art_row(self, harness, lambda_context):
        harness.art_repo.get.return_value = {"origin": "human", "object_key": "k"}
        harness.patch_result = _patch_result(ok=False)
        response = self._delete(lambda_context)
        assert response["statusCode"] == 422
        assert not harness.art_repo.stage_delete.called
        assert not harness.mark.called

    def test_deleting_an_empty_slot_is_not_an_error(self, harness, lambda_context):
        harness.art_repo.get.return_value = None
        response = self._delete(lambda_context)
        assert response["statusCode"] == 200
        assert not harness.art_repo.stage_delete.called
        assert not harness.mark.called


class TestAspectContract:
    """A mismatched image must not be reported as if it matched its slot.

    The server does not crop — the browser bakes — so an API caller can store a
    portrait in the ``square`` slot. Echoing only the slot's ratio made the record
    self-contradictory (``1:1`` beside 1200x1600 pixels). Found in post-deploy
    validation, not by any pre-existing test.
    """

    def test_slot_shape_and_image_shape_are_reported_separately(self, harness, lambda_context):
        from api.handler import handler

        harness.store.return_value = _stored(width=1200, height=1600)
        response = handler(
            _event("PUT", "/entities/e-1/key-art/square", body={"imageBase64": _b64(_png())}),
            lambda_context,
        )

        assert response["statusCode"] == 200
        art = json.loads(response["body"])["data"]["art"]
        assert art["aspect"] == "1:1", "the square slot still reserves a 1:1 frame"
        assert art["imageAspect"] == "3:4", "but the pixels are reported as they are"

    def test_a_degenerate_dimension_yields_no_image_aspect(self, harness, lambda_context):
        """Zero height cannot be a ratio, and inventing one would be worse than null.

        Reachable for a row written by a path that never measured the image — the
        merge copy records zeros deliberately.
        """
        from api.handler import handler

        harness.store.return_value = _stored(width=0, height=0)
        response = handler(
            _event("PUT", "/entities/e-1/key-art/poster", body={"imageBase64": _b64(_png())}),
            lambda_context,
        )

        assert response["statusCode"] == 200
        art = json.loads(response["body"])["data"]["art"]
        assert art["imageAspect"] is None
