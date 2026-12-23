"""Tests for GET /permissions/registry.

The registry read surface must expose ``schemaVersion`` (camelCased at the API
boundary) alongside the existing ``actionCategories`` / ``resourceGroups`` keys,
additively — the authoring UI and the frontend mirror pin the version.
"""

from __future__ import annotations

import json

from shared_utilities.permissions import ACTIONS, SCHEMA_VERSION, WILDCARD_ACTIONS


def _invoke_registry() -> dict:
    """Call the get_registry route function and return the parsed JSON body."""
    from routes.get_registry import get_registry

    response = get_registry()
    return json.loads(response.body)


class TestGetRegistrySchemaVersion:
    def test_response_includes_schema_version_camelcased(self) -> None:
        """``schema_version`` is surfaced as ``schemaVersion`` in ``data``."""
        body = _invoke_registry()
        assert "data" in body
        data = body["data"]
        assert data["schemaVersion"] == SCHEMA_VERSION
        # snake_case key must NOT leak through the camelCase boundary.
        assert "schema_version" not in data

    def test_existing_keys_preserved(self) -> None:
        """The change is additive — existing keys are untouched."""
        data = _invoke_registry()["data"]
        assert "actionCategories" in data
        assert "resourceGroups" in data
        # A couple of the reconciled resources appear in the grouped output.
        assert "integrations" in data["resourceGroups"]
        assert "platform" in data["resourceGroups"]

    def test_action_categories_shape(self) -> None:
        """All action categories remain present (including ``model``, ``review``, ``privacy``)."""
        categories = _invoke_registry()["data"]["actionCategories"]
        assert set(categories) == {
            "crud",
            "lifecycle",
            "execution",
            "membership",
            "admin",
            "content",
            "connector",
            "audit",
            "model",
            "review",
            # PersonaIdentity: ``redact``, the erasure action. Catalogued *and*
            # projected: the sibling test below fails if a category is catalogued and
            # not projected, which is exactly how this one was caught.
            "privacy",
            # ``hold`` — placing or releasing a named hold on an asset (a held asset is
            # never purged), separate from ``delete``.
            "retention",
            # ``moderate`` — deleting another user's ad-hoc comment. Caught the same
            # way ``privacy`` and ``review`` were: catalogued in ``ACTIONS`` and
            # missing from the projection, so the authoring UI could not offer it.
            "comment",
            # ``identify`` — "who, among the stored biometrics, is this probe"
            # Its own category because a pipeline principal
            # must be able to ask the question without holding ``entities.faces:read``,
            # which would let it enumerate stored face templates.
            "query",
            # Service-to-service provenance plumbing (``declare_provenance``,
            # ``verify_run``): catalogued so a ceiling may carry them; no role does.
            "provenance",
            # ``send`` — writing a notification into another member's inbox.
            "notification",
            # ``suppress_triggers`` — register an asset without starting pipelines.
            "registration",
            # ``open`` — the entry permission of a Space (``spaces.<id>:open``).
            "space",
        }

    def test_projection_covers_every_catalogued_action(self) -> None:
        """The read surface is a faithful view of the catalog (AC #1).

        Every registered action except the ``*`` wildcard (grammar, not a
        selectable entry) MUST appear in exactly one projected category, so an
        authoring UI can offer every catalogued action — e.g. ``models:invoke``.
        Guards against a category (like ``model``) being dropped from the
        projection while its actions/resources stay in the catalog.
        """
        categories = _invoke_registry()["data"]["actionCategories"]
        projected = {action for actions in categories.values() for action in actions}
        assert projected == ACTIONS - WILDCARD_ACTIONS
