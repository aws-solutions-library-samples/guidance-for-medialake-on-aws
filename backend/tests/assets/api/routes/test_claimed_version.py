"""Registering a landed object as the next version of a representation it names.

The explicit version link (the ``medialake.version-of`` annotation, or the
``version_of`` intent a generated-media save declares). Before it existed the intent had nowhere to go: a copy to a new key
always minted a new asset, so a save that said "make this a new version of that
representation" produced an unrelated asset instead.

Distinct from the ordinary ``NEW_VERSION`` path, which handles the same
``storage_uri`` re-ingested with changed bytes. There the prior Location is known
and its LOCPTR is repointed. Here the bytes are at a NEW uri, so three things have
to happen together — bump the version, attach the Location, mint a LOCPTR for it —
and omitting the last leaves the object registered to nothing.

"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest
from api.routes import create_asset as mod
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain.register_request import StorageLocationIn

from tests.assets.location_helpers import resolve_synthetic, wire_loc

CTX = SimpleNamespace(user_id="connector-worker", tenant_id="t-1", correlation_id="corr-1")


def _location(uri):
    """A registration Location for ``uri``, resolved the way the route resolves it."""
    location = StorageLocationIn(**wire_loc(uri, "conn-1"))
    resolve_synthetic(location, "t-1")
    return location


def _req(uri="s3://intake/shared/t-1/generated/job-1/0-image.png"):
    return SimpleNamespace(
        source="connector",
        size=1234,
        connector_id="conn-1",
        produced_by=None,
        suppress_triggers=False,
        checksum=SimpleNamespace(algorithm="CRC64NVME", value="hash-new"),
        storage_location=_location(uri),
    )


def _context(asset_id="asset-1", rep_id="rep-9"):
    return {"asset_id": asset_id, "representation_id": rep_id, "purpose": None}


@pytest.fixture
def repo():
    with patch.object(mod, "_repository") as repository:
        repository.find_meta_core.return_value = {"asset_id": "asset-1"}
        repository.get_representation_subtree.return_value = [
            {"entity_type": "component", "component_id": "comp-7"},
            {"entity_type": "representation"},
        ]
        yield repository


@pytest.fixture
def supersede():
    with patch.object(mod, "supersede_representation") as fn:
        fn.return_value = {
            "asset_id": "asset-1",
            "representation_id": "rep-9",
            "from_version_id": "ver-old",
            "to_version_id": "ver-new",
            "purposes": ["proxy/viewing"],
            "structure": "single_file",
            "size_bytes": 1234,
        }
        yield fn


@pytest.fixture(autouse=True)
def published():
    with patch.object(mod, "publish_event") as fn:
        yield fn


class TestRefusals:
    """A half-formed claim is refused rather than guessed at."""

    def test_no_representation_is_refused(self, repo):
        # The alternative is superseding whichever representation the parse landed
        # on, which is a silent, wrong, irreversible write.
        with pytest.raises(NotFoundError, match="both the asset and the representation"):
            mod._apply_claimed_version(CTX, _req(), _context(rep_id=None), "hash-new")

    def test_no_asset_is_refused(self, repo):
        with pytest.raises(NotFoundError, match="both the asset and the representation"):
            mod._apply_claimed_version(CTX, _req(), _context(asset_id=None), "hash-new")

    def test_a_missing_target_asset_is_refused(self, repo):
        repo.find_meta_core.return_value = None
        with pytest.raises(NotFoundError, match="version target asset"):
            mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")

    def test_a_representation_with_no_component_is_refused(self, repo):
        # Nothing to hang the Location on, so the version would have no bytes.
        repo.get_representation_subtree.return_value = [{"entity_type": "representation"}]
        with pytest.raises(NotFoundError, match="no component to version"):
            mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")

    def test_nothing_is_written_when_it_refuses(self, repo, supersede):
        with pytest.raises(NotFoundError):
            mod._apply_claimed_version(CTX, _req(), _context(rep_id=None), "hash-new")
        supersede.assert_not_called()
        repo.put_location.assert_not_called()
        repo.put_locptr.assert_not_called()


class TestTheThreeWritesThatMustHappenTogether:
    def test_the_representation_is_versioned(self, repo, supersede):
        mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        kwargs = supersede.call_args.kwargs
        assert kwargs["asset_id"] == "asset-1"
        assert kwargs["rep_id"] == "rep-9"
        assert kwargs["new_content_hash"] == "hash-new"

    def test_the_new_location_is_attached(self, repo, supersede):
        # Without this the version exists and points at the OLD bytes.
        mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        args = repo.put_location.call_args.args
        assert args[1:4] == ("asset-1", "rep-9", "comp-7")
        assert args[4]["uri"].endswith("0-image.png")

    def test_the_new_uri_gets_its_own_identity_pointer(self, repo, supersede):
        # Without it a re-ingest of this uri resolves NEW_ASSET and mints a
        # duplicate of content already versioned onto this representation.
        mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        kwargs = repo.put_locptr.call_args.kwargs
        assert kwargs["asset_id"] == "asset-1"
        assert kwargs["rep_id"] == "rep-9"
        assert kwargs["comp_id"] == "comp-7"
        assert kwargs["content_hash"] == "hash-new"

    def test_the_locptr_points_at_the_landed_uri(self, repo, supersede):
        uri = "s3://intake/user/t-1/u-1/generated/job-2/0-clip.mp4"
        mod._apply_claimed_version(CTX, _req(uri), _context(), "hash-new")
        assert repo.put_locptr.call_args.args[2] == uri


class TestWhatItReports:
    def test_it_names_the_version_it_created(self, repo, supersede):
        body = mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        payload = body.body if hasattr(body, "body") else body
        text = payload if isinstance(payload, str) else str(payload)
        assert '"versionId": "ver-new"' in text
        # The prior version, so a caller can see what it can restore to. Its row is
        # kept, which is what "the original is never superseded" means: a version
        # is created, and nothing is destroyed.
        assert '"previousVersionId": "ver-old"' in text

    def test_it_names_the_decision(self, repo, supersede):
        body = mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        assert '"version_of"' in str(body.body if hasattr(body, "body") else body)

    def test_both_events_are_published(self, repo, supersede, published):
        # The Location and the version are two facts and two consumers: lineage
        # reads the supersede, storage reconciliation reads the location.
        mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        names = [type(c.args[0]).__name__ for c in published.call_args_list]
        assert "ComponentLocationAdded" in names
        assert "RepresentationSuperseded" in names

    def test_the_supersede_event_names_both_versions(self, repo, supersede, published):
        mod._apply_claimed_version(CTX, _req(), _context(), "hash-new")
        event = next(
            c.args[0]
            for c in published.call_args_list
            if type(c.args[0]).__name__ == "RepresentationSuperseded"
        )
        assert (event.version_id, event.previous_version_id) == ("ver-new", "ver-old")


class TestAttachedPurposeIsParseable:
    """The attach branches hardcoded bare types that do not parse.

    ``"source"`` and ``"derived"`` are types, not ``type/subtype`` pairs, so every
    attach without an explicit ``medialake-representation-purpose`` tag failed with
    *"purpose must be spelled 'type/subtype'"*. Seen live: a
    ``representation_of`` save 400'd at the connector, which is how the branch was
    found never to have run.
    """

    def test_the_default_is_a_registered_purpose(self):
        from domain.purposes import DEFAULT_ATTACHED_PURPOSES, Purpose

        for value in DEFAULT_ATTACHED_PURPOSES:
            # Parses and is in the registry, which is what the boundary enforces.
            assert Purpose.parse(value)

    def test_it_is_not_source_original(self):
        # source/original means the bytes exactly as THIS asset was ingested, and
        # there is only ever one such set. An attached copy is not it.
        from domain.purposes import DEFAULT_ATTACHED_PURPOSES, SOURCE_ORIGINAL

        assert SOURCE_ORIGINAL not in DEFAULT_ATTACHED_PURPOSES

    def test_neither_branch_still_hardcodes_a_bare_type(self):
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[4]
            / "src"
            / "assets"
            / "api"
            / "routes"
            / "create_asset.py"
        ).read_text(encoding="utf-8")
        assert 'else ["derived"]' not in source
        assert 'else ["source"]' not in source


class TestAttachedObjectGetsAnIdentityPointer:
    """An attached object needs a LOCPTR as much as a minted one does.

    The mint path writes one inside its transaction. Neither attach path wrote one
    at all, which was confirmed live: an object attached by RECONCILE-additive had
    no pointer, so re-ingesting the same uri resolved NEW_ASSET and would have
    minted a duplicate of content already on the asset — exactly the collision the
    pointer prevents.
    """

    URI = "s3://intake/shared/t-1/generated/job-1/0-image.png"

    def _res(self, uri=None):
        return {
            "asset_id": "asset-1",
            "representation_id": "rep-new",
            "components": [{"component_id": "comp-1"}],
            "locations": [
                {
                    "component_id": "comp-1",
                    "location_id": "loc-1",
                    "provider": "s3",
                    "uri": uri or self.URI,
                }
            ],
        }

    def test_the_pointer_names_the_attached_representation(self, repo):
        mod._mint_attached_locptr(CTX, _req(self.URI), self._res(), "hash-1")
        kwargs = repo.put_locptr.call_args.kwargs
        assert kwargs["asset_id"] == "asset-1"
        assert kwargs["rep_id"] == "rep-new"
        assert kwargs["comp_id"] == "comp-1"
        assert kwargs["loc_id"] == "loc-1"

    def test_it_points_at_the_landed_uri(self, repo):
        mod._mint_attached_locptr(CTX, _req(self.URI), self._res(), "hash-1")
        assert repo.put_locptr.call_args.args[2] == self.URI

    def test_it_matches_the_landed_uri_not_just_the_first_location(self, repo):
        # A representation can carry several. Writing the pointer for the wrong one
        # would leave THIS object unpointed and mis-key another.
        res = self._res()
        res["locations"].insert(
            0, {"component_id": "comp-9", "location_id": "loc-9", "uri": "s3://other/x.png"}
        )
        mod._mint_attached_locptr(CTX, _req(self.URI), res, "hash-1")
        assert repo.put_locptr.call_args.kwargs["loc_id"] == "loc-1"

    def test_nothing_is_written_when_no_location_matches(self, repo):
        mod._mint_attached_locptr(CTX, _req("s3://intake/elsewhere.png"), self._res(), "hash-1")
        repo.put_locptr.assert_not_called()

    def test_a_claimed_uri_is_not_an_error(self, repo):
        # Another registration already claims it, which is the outcome the pointer
        # exists to produce. Raising would fail an attach that succeeded.
        from infra.repositories import LocptrConflict

        repo.put_locptr.side_effect = LocptrConflict("s3", "uri")
        mod._mint_attached_locptr(CTX, _req(self.URI), self._res(), "hash-1")


class TestRegisterRepresentationReportsItsLocations:
    def test_the_location_id_is_returned(self):
        # It exists only inside register_representation, and the caller needs it to
        # mint the pointer.
        from domain.representation_service import _register_representation

        source = _register_representation.__doc__ or ""
        assert source is not None
        # Structural, not behavioural: pinned so the field is not dropped as unused.
        # The public register_representation wraps this to clean up a failed create.
        import inspect

        body = inspect.getsource(_register_representation)
        assert '"locations": written_locations' in body
