"""``ensure_index`` — idempotent provisioning of tenant face indexes.

Creation is idempotent **by construction**, and these tests pin the construction
rather than the outcome. The winner of a conditional-put race calls
``CreateCollection``; losers poll the winner's row; a claim whose lease has lapsed is
taken over rather than waited on forever. Without the claim, two concurrent
first-attachments both create and one has to know that
``ResourceAlreadyExistsException`` means success — which is true, and is exactly the
kind of thing that gets "fixed" into a raise by somebody reading it later.

The other rule worth a test: a caller must not index into a collection whose model
version is not yet recorded. A similarity score is meaningless without the model that
produced it, and the version is pinned per collection at creation — so a vector
stored before the registry row carries it is a vector whose future matches cannot be
interpreted. The same rule, one level up, is why a custom index on a DIFFERENT model
version than the tenant default is refused: ``identify`` merges candidates across the
tenant's indexes and a cross-version merge compares numbers that mean different things.

"""

from __future__ import annotations

from unittest.mock import patch

import pytest

COLLECTION_PREFIX = "mlake-dev-t-tenant-1-"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("FACES_ENABLED", "true")
    monkeypatch.setenv("FACES_ENROLLMENT_ENABLED", "true")


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """The poll budget is real time in production and pointless in a test."""
    import infra.face_index_provisioner as module

    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)


def _module():
    import infra.face_index_provisioner as module

    return module


def _route():
    import routes.face_collection as module

    return module


def _default_id():
    return _module().default_collection_id("tenant-1")


class TestEnsureDefaultIndex:
    def test_an_active_collection_is_returned_without_touching_rekognition(self):
        module = _module()
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
        ):
            identity.get_collection.return_value = {
                "collection_id": _default_id(),
                "status": "active",
                "face_model_version": "7.0",
            }
            result = module.ensure_index("tenant-1")

        assert result["status"] == "active"
        identity.claim_collection.assert_not_called()
        rek.create_collection.assert_not_called()

    def test_the_winner_creates_registers_and_activates(self):
        module = _module()
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
            patch.object(module, "_register_for_teardown") as register,
        ):
            identity.get_collection.return_value = None
            identity.claim_collection.return_value = {
                "collection_id": _default_id(),
                "status": "provisioning",
            }
            rek.create_collection.return_value = {
                "face_model_version": "7.0",
                "arn": "arn:aws:...:c",
            }

            result = module.ensure_index("tenant-1")

        rek.create_collection.assert_called_once()
        register.assert_called_once()
        activate = identity.activate_collection.call_args.kwargs
        # The pinned model version reaches the registry row. Without it a stored
        # vector's future similarity scores cannot be interpreted.
        assert activate["face_model_version"] == "7.0"
        assert activate["arn"] == "arn:aws:...:c"
        assert result["status"] == "active"
        assert result["face_model_version"] == "7.0"

    def test_a_loser_polls_the_winners_row_and_never_creates(self):
        """Two concurrent first-attachments must not both call CreateCollection."""
        module = _module()
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
        ):
            identity.get_collection.side_effect = [
                None,  # nothing yet when we look
                {"collection_id": "c", "status": "provisioning"},  # winner still working
                {"collection_id": "c", "status": "active", "face_model_version": "7.0"},
            ]
            identity.claim_collection.return_value = None  # somebody else won

            result = module.ensure_index("tenant-1")

        assert result["status"] == "active"
        rek.create_collection.assert_not_called()
        identity.activate_collection.assert_not_called()

    def test_a_loser_that_times_out_raises_rather_than_indexing(self):
        module = _module()
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
        ):
            identity.get_collection.return_value = None
            identity.claim_collection.return_value = None

            with pytest.raises(RuntimeError, match="still provisioning"):
                module.ensure_index("tenant-1")

        rek.create_collection.assert_not_called()

    def test_a_live_provisioning_row_is_polled_not_taken_over(self):
        """The lease has not lapsed → the claimant is presumed alive → poll."""
        module = _module()
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
        ):
            identity.get_collection.return_value = {
                "collection_id": _default_id(),
                "status": "provisioning",
            }
            identity.take_over_stale_claim.return_value = None  # lease still live
            with pytest.raises(RuntimeError, match="still provisioning"):
                module.ensure_index("tenant-1")

        identity.take_over_stale_claim.assert_called_once()
        identity.claim_collection.assert_not_called()
        rek.create_collection.assert_not_called()

    def test_a_stale_provisioning_row_is_taken_over_and_finished(self):
        """A claimant that died between the claim and activation must not wedge the
        tenant. Once the lease lapses the next caller takes the claim and completes it."""
        module = _module()
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
            patch.object(module, "_register_for_teardown"),
        ):
            identity.get_collection.return_value = {
                "collection_id": _default_id(),
                "status": "provisioning",
            }
            identity.take_over_stale_claim.return_value = {
                "collection_id": _default_id(),
                "status": "provisioning",
            }
            rek.create_collection.return_value = {"face_model_version": "7.0", "arn": "a"}

            result = module.ensure_index("tenant-1")

        rek.create_collection.assert_called_once()  # already-exists is success inside
        identity.activate_collection.assert_called_once()
        assert result["status"] == "active"

    def test_the_collection_id_is_derived_not_configured(self):
        module = _module()
        seen = []
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
        ):
            identity.get_collection.side_effect = lambda _tenant, collection_id: (
                seen.append(collection_id) or {"collection_id": collection_id, "status": "active"}
            )
            module.ensure_index("tenant-1")
            module.ensure_index("tenant-2")
            rek.create_collection.assert_not_called()

        assert seen[0] != seen[1]
        assert all(item.startswith("mlake-dev-t-") for item in seen)


class TestEnsureCustomIndex:
    def _active_default(self, version="7.0"):
        return {
            "collection_id": _default_id(),
            "status": "active",
            "face_model_version": version,
            "is_default": True,
        }

    def test_a_custom_index_is_claimed_with_the_cap_counter(self):
        module = _module()
        custom_id = module.custom_collection_id("tenant-1", "newsroom")
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
            patch.object(module, "_register_for_teardown"),
        ):

            def get_collection(_tenant, cid):
                return self._active_default() if cid == _default_id() else None

            identity.get_collection.side_effect = get_collection
            identity.claim_custom_collection.return_value = {
                "collection_id": custom_id,
                "status": "provisioning",
            }
            rek.create_collection.return_value = {"face_model_version": "7.0", "arn": "a"}

            result = module.ensure_index("tenant-1", index_slug="newsroom", display_name="Newsroom")

        kwargs = identity.claim_custom_collection.call_args.kwargs
        assert kwargs["default_collection_id"] == _default_id()
        assert kwargs["max_custom"] == module.MAX_CUSTOM_FACE_INDEXES
        assert result["status"] == "active"
        assert result["collection_id"] == custom_id
        assert custom_id.startswith(_default_id() + "-")

    def test_a_model_version_mismatch_rolls_the_claim_back_and_refuses(self):
        """``identify`` merges across the tenant's indexes. Two model versions in one
        tenant would compare numbers that mean different things."""
        module = _module()
        custom_id = module.custom_collection_id("tenant-1", "archive")
        with (
            patch.object(module, "_identity") as identity,
            patch.object(module, "_rekognition") as rek,
            patch.object(module, "_register_for_teardown") as register,
        ):

            def get_collection(_tenant, cid):
                return self._active_default("6.0") if cid == _default_id() else None

            identity.get_collection.side_effect = get_collection
            identity.claim_custom_collection.return_value = {
                "collection_id": custom_id,
                "status": "provisioning",
            }
            rek.create_collection.return_value = {"face_model_version": "7.0", "arn": "a"}

            with pytest.raises(module.ModelVersionMismatchError, match="not be comparable"):
                module.ensure_index("tenant-1", index_slug="archive")

        identity.rollback_claim.assert_called_once()
        identity.activate_collection.assert_not_called()
        # The Rekognition collection now exists and this role cannot delete it —
        # so it is registered for the sweeper even though the row is gone.
        register.assert_called_once()

    def test_a_conflict_or_cap_from_the_claim_propagates(self):
        from infra.identity_repository import FaceIndexCapError, FaceIndexConflictError

        module = _module()
        for error in (FaceIndexConflictError("x"), FaceIndexCapError(10)):
            with (
                patch.object(module, "_identity") as identity,
                patch.object(module, "_rekognition") as rek,
            ):
                identity.get_collection.side_effect = lambda _t, cid: (
                    self._active_default() if cid == _default_id() else None
                )
                identity.claim_custom_collection.side_effect = error
                with pytest.raises(type(error)):
                    module.ensure_index("tenant-1", index_slug="x")
                rek.create_collection.assert_not_called()

    def test_the_reserved_slug_is_refused_before_any_io(self):
        from domain.face_collection import CollectionIdError

        module = _module()
        with patch.object(module, "_identity") as identity:
            with pytest.raises(CollectionIdError, match="reserved"):
                module.custom_collection_id("tenant-1", "default")
            identity.get_collection.assert_not_called()


class TestRouteWrapper:
    """``routes.face_collection.ensure_collection`` keeps its error shape and delegates."""

    def test_faces_disabled_refuses_before_deriving_an_id(self, monkeypatch):
        from shared_utilities.exceptions import ValidationError

        monkeypatch.setenv("FACES_ENABLED", "false")
        route = _route()
        with patch.object(route.provisioner, "ensure_index") as ensure:
            with pytest.raises(ValidationError, match="faces.enabled"):
                route.ensure_collection("tenant-1")
        ensure.assert_not_called()

    def test_an_untenable_tenant_id_is_a_client_error_not_a_crash(self):
        from shared_utilities.exceptions import ValidationError

        route = _route()
        with patch.object(route.provisioner, "ensure_index") as ensure:
            with pytest.raises(ValidationError):
                route.ensure_collection("!!!")
        ensure.assert_not_called()

    def test_delegates_to_the_shared_provisioner(self):
        route = _route()
        with patch.object(route.provisioner, "ensure_index") as ensure:
            ensure.return_value = {"status": "active"}
            assert route.ensure_collection("tenant-1") == {"status": "active"}
        ensure.assert_called_once_with("tenant-1")
