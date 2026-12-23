"""GET /permissions/registry — Return the permissions registry (action categories + resource groups)."""

from aws_lambda_powertools import Tracer
from handler import app

from shared_utilities import json_response
from shared_utilities.permissions import (
    ADMIN_ACTIONS,
    AUDIT_ACTIONS,
    COMMENT_ACTIONS,
    CONNECTOR_ACTIONS,
    CONTENT_ACTIONS,
    CRUD_ACTIONS,
    EXECUTION_ACTIONS,
    LIFECYCLE_ACTIONS,
    MEMBERSHIP_ACTIONS,
    MODEL_ACTIONS,
    NOTIFICATION_ACTIONS,
    PRIVACY_ACTIONS,
    PROVENANCE_ACTIONS,
    QUERY_ACTIONS,
    REGISTRATION_ACTIONS,
    RESOURCES,
    RETENTION_ACTIONS,
    REVIEW_ACTIONS,
    SCHEMA_VERSION,
    SPACE_ACTIONS,
)

tracer = Tracer()


@app.get("/permissions/registry")
@tracer.capture_method
def get_registry():
    """Return the full permissions registry.

    Returns the registry ``schemaVersion``, the action categories, and the
    complete resource set grouped by top-level resource for convenience.
    ``schemaVersion`` lets consumers (the authoring UI, the registry mirror)
    pin/interpret the registry revision.

    Every non-wildcard action category in the catalog is projected here so the
    read surface is a faithful view of the single source of truth (AC #1) — an
    authoring UI must be able to offer ``models:invoke`` (``model`` category)
    for the registered ``models``/``models.aliases`` resources, not just the
    resources without their actions. ``WILDCARD_ACTIONS`` (``*``) is intentionally
    omitted: the wildcard is grammar, not a selectable catalog entry.
    """
    action_categories = {
        "crud": sorted(CRUD_ACTIONS),
        "lifecycle": sorted(LIFECYCLE_ACTIONS),
        "execution": sorted(EXECUTION_ACTIONS),
        "membership": sorted(MEMBERSHIP_ACTIONS),
        "admin": sorted(ADMIN_ACTIONS),
        "content": sorted(CONTENT_ACTIONS),
        "connector": sorted(CONNECTOR_ACTIONS),
        "audit": sorted(AUDIT_ACTIONS),
        "model": sorted(MODEL_ACTIONS),
        # ``review`` carries the review-service verbs (assign / decide / admin).
        # ``admin`` is also the action token behind the platform-plane
        # ``schemas:admin`` authority, so leaving this category unprojected hid
        # three catalogued actions from the authoring UI.
        "review": sorted(REVIEW_ACTIONS),
        # ``privacy`` carries ``redact`` — the segment redaction an erasure performs
        # Its own category rather than a ``crud`` or
        # ``lifecycle`` member because it is neither: it is the one action that
        # rewrites an immutable committed version, and an authoring UI grouping it
        # with ``update`` would invite granting it alongside ordinary edits.
        "privacy": sorted(PRIVACY_ACTIONS),
        "retention": sorted(RETENTION_ACTIONS),
        # ``comment`` carries ``moderate`` — deleting ANOTHER user's ad-hoc comment.
        # Its own category rather than a ``crud`` member because ``delete`` there
        # already means "delete your own", and an authoring UI that grouped the two
        # would let someone grant moderation by reaching for ordinary delete.
        #
        # It was catalogued in ``ACTIONS`` and NOT projected here, which is the exact
        # failure the sibling test describes and the second time it has happened
        # (``review`` was the first). The projection is not derived from ``ACTIONS``
        # because each category needs its own reasoning attached — so the test that
        # compares the two is what makes the omission catchable at all.
        "comment": sorted(COMMENT_ACTIONS),
        "provenance": sorted(PROVENANCE_ACTIONS),
        "registration": sorted(REGISTRATION_ACTIONS),
        # ``notification`` carries ``send`` — writing into another member's inbox.
        # Its own category rather than ``crud`` so an authoring UI cannot grant it
        # by reaching for ``notifications:update`` (own-inbox state).
        "notification": sorted(NOTIFICATION_ACTIONS),
        # ``query`` carries ``identify`` — "who, among the stored biometrics, is this
        # probe" (``entities.faces:identify`` on POST /entities/identify). Its own
        # category rather than a ``content`` or ``crud`` member because it is a
        # question, not a read of the stored set: the pipeline principal must be able
        # to ask it WITHOUT ``entities.faces:read``, which would let a node enumerate
        # every stored face template. An authoring UI that grouped the two would
        # invite granting exactly the enumeration the split exists to withhold.
        #
        # Third time an action was catalogued and left unprojected (after ``review``
        # and ``comment``), and again the sibling test is what caught it.
        "query": sorted(QUERY_ACTIONS),
        # ``space`` carries ``open`` — the entry permission of a Space
        # (``spaces.<id>:open``). Its own category so no data grant reads as a way in.
        "space": sorted(SPACE_ACTIONS),
    }

    # Group resources by top-level prefix
    resource_groups: dict[str, list[str]] = {}
    for resource in sorted(RESOURCES):
        top_level = resource.split(".")[0]
        resource_groups.setdefault(top_level, []).append(resource)

    return json_response(
        data={
            # snake_case key → camelCased to ``schemaVersion`` by json_response.
            "schema_version": SCHEMA_VERSION,
            "actionCategories": action_categories,
            "resourceGroups": resource_groups,
        },
    )
