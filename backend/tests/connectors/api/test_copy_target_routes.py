"""The create and delete routes with a copying connector type and its target.

A type that declares ``copy_target`` is refused at create for a target the rules do not
allow, and records its target for the repository; a connector others copy into answers
409 to a delete (the preview included) until they are deleted.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from tests._support.connector_templates import version_entry
from tests.connectors.api.test_create_connector_generic_path import route  # noqa: F401

COPYING_TEMPLATE = {
    "parameters": [
        {"name": "destinationConnectorId", "type": "text", "label": "Target", "required": True},
        {"name": "destinationPrefix", "type": "text", "label": "Path", "required": True},
    ],
    "capabilities": ["poll"],
    "immutable_parameters": ["destinationConnectorId", "destinationPrefix"],
    "copy_target": {"connector": "destinationConnectorId", "prefix": "destinationPrefix"},
}

TARGET = {
    "connector_id": "s3-1",
    "tenant_id": "tenant-test",
    "connector_type": "s3",
    "status": "active",
    "config": {"bucketName": "media", "prefix": "in/"},
}


def _copying(route, *, target=TARGET):  # noqa: F811
    route.repository.get_latest_version.return_value = version_entry(template=COPYING_TEMPLATE)
    route.repository.get_connector.side_effect = lambda cid, tenant=None: (
        dict(target) if target and cid == target["connector_id"] else None
    )


def _create(route, prefix="in/box/"):  # noqa: F811
    route.handler.app.current_event = MagicMock(
        json_body={
            "name": "Box",
            "connectorType": "copier",
            "config": {"destinationConnectorId": "s3-1", "destinationPrefix": prefix},
        }
    )
    return route.module.create_connector()


def _error(response) -> dict:
    return json.loads(response.body)["error"]


def test_a_copier_records_its_target_for_the_repository(route) -> None:  # noqa: F811
    _copying(route)
    response = _create(route)
    assert response.status_code == 202, response.body
    extra = route.repository.create_connector.call_args.kwargs["extra_fields"]
    assert extra["copy_target_connector_id"] == "s3-1"
    assert extra["copy_target_prefix"] == "in/box/"


def test_a_path_outside_the_targets_scope_is_refused_before_anything_exists(route) -> None:  # noqa: F811
    _copying(route)
    response = _create(route, prefix="elsewhere/")
    assert response.status_code == 400
    assert _error(response)["code"] == "COPY_TARGET_OUTSIDE_SCOPE"
    route.repository.create_connector.assert_not_called()


def test_a_missing_target_is_not_found(route) -> None:  # noqa: F811
    _copying(route, target=None)
    response = _create(route)
    assert response.status_code == 404
    assert _error(response)["code"] == "COPY_TARGET_NOT_FOUND"


def test_an_overlapping_path_is_a_conflict(route) -> None:  # noqa: F811
    from domain.copy_target import CopyTargetOverlap

    _copying(route)
    route.repository.create_connector.side_effect = CopyTargetOverlap(
        target_id="s3-1", prefix="in/box/", existing_id="box-0", existing="in/"
    )
    response = _create(route)
    assert response.status_code == 409
    assert _error(response)["code"] == "COPY_TARGET_OVERLAP"


def _delete(route, confirm=True):  # noqa: F811
    route.handler.app.current_event = MagicMock(
        json_body={"confirm": confirm, "mode": "keep_assets"}
    )
    return route.module.delete_connector("s3-1")


def test_a_target_answers_409_to_the_preview_and_the_delete(route) -> None:  # noqa: F811
    route.repository.get_connector.return_value = dict(TARGET)
    route.repository.copy_targets_registered.return_value = ({"box-1": "in/box/"}, 1)
    for confirm in (False, True):
        response = _delete(route, confirm)
        assert response.status_code == 409
        error = _error(response)
        assert error["code"] == "CONNECTOR_TARGETED"
        assert error["details"] == [{"connectorId": "box-1"}]
    route.repository.apply_change.assert_not_called()


def test_a_copier_created_after_the_check_still_stops_the_delete(route) -> None:  # noqa: F811
    from domain.copy_target import ConnectorTargeted

    route.repository.get_connector.return_value = dict(TARGET)
    route.repository.apply_change.side_effect = ConnectorTargeted("s3-1", ["box-9"])
    response = _delete(route)
    assert response.status_code == 409
    assert _error(response)["details"] == [{"connectorId": "box-9"}]
