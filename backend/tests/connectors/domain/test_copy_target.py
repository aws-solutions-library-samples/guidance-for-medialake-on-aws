"""Where a copying connector writes, and what its target must allow."""

from __future__ import annotations

import pytest

from connectors.domain import copy_target as ct
from connectors.domain.declaration import DeclarationError, declaration_of

TENANT = "t1"


def _target(**extra):
    return {
        "connector_id": "s3-1",
        "connector_type": "s3",
        "status": "active",
        "config": {"bucketName": "media", "prefix": "incoming/"},
        **extra,
    }


_LIVE = object()


def _check(prefix="incoming/box/", target=_LIVE, target_id="s3-1"):
    ct.check_target(
        tenant_id=TENANT,
        target_id=target_id,
        prefix=prefix,
        target=_target() if target is _LIVE else target,
        field="destinationConnectorId",
        prefix_field="destinationPrefix",
    )


def test_a_path_inside_the_watched_prefix_of_a_live_s3_connector_is_allowed():
    _check()


@pytest.mark.parametrize(
    ("kwargs", "status", "code", "field"),
    [
        ({"target_id": ""}, 400, "COPY_TARGET_REQUIRED", "destinationConnectorId"),
        ({"target": None}, 404, "COPY_TARGET_NOT_FOUND", "destinationConnectorId"),
        (
            {"target": _target(status="deleted")},
            404,
            "COPY_TARGET_NOT_FOUND",
            "destinationConnectorId",
        ),
        (
            {"target": _target(connector_type="tams")},
            400,
            "COPY_TARGET_TYPE",
            "destinationConnectorId",
        ),
        ({"prefix": ""}, 400, "COPY_TARGET_PREFIX", "destinationPrefix"),
        ({"prefix": "incoming/box"}, 400, "COPY_TARGET_PREFIX", "destinationPrefix"),
        ({"prefix": "/incoming/box/"}, 400, "COPY_TARGET_PREFIX", "destinationPrefix"),
        ({"prefix": "incoming//box/"}, 400, "COPY_TARGET_PREFIX", "destinationPrefix"),
        ({"prefix": "incoming/../box/"}, 400, "COPY_TARGET_PREFIX", "destinationPrefix"),
        ({"prefix": "incoming/" + "x" * 600 + "/"}, 400, "COPY_TARGET_PREFIX", "destinationPrefix"),
        ({"prefix": "elsewhere/box/"}, 400, "COPY_TARGET_OUTSIDE_SCOPE", "destinationPrefix"),
    ],
)
def test_a_target_the_rules_do_not_allow_is_refused(kwargs, status, code, field):
    with pytest.raises(ct.CopyTargetRefused) as info:
        _check(**kwargs)
    assert (info.value.status, info.value.code, info.value.field) == (status, code, field)


def test_in_a_managed_bucket_the_path_is_in_the_tenants_shared_area():
    managed = _target(ownership="managed", config={"bucketName": "intake", "prefix": ""})
    _check(prefix=f"shared/{TENANT}/box/abcd1234/", target=managed)
    with pytest.raises(ct.CopyTargetRefused, match="shared/t1/"):
        _check(prefix="shared/other-tenant/box/", target=managed)
    with pytest.raises(ct.CopyTargetRefused):
        _check(prefix=f"user/{TENANT}/u1/box/", target=managed)


def test_overlapping_paths_on_one_target_are_found():
    registered = {"box-1": "incoming/box/a/", "box-2": "incoming/box/b/"}
    overlap = ct.find_copy_overlap(target_id="s3-1", prefix="incoming/box/", registered=registered)
    assert overlap is not None and overlap.existing_id == "box-1"
    assert (
        ct.find_copy_overlap(target_id="s3-1", prefix="incoming/box/c/", registered=registered)
        is None
    )


def test_a_targeted_connector_names_its_copiers():
    exc = ct.ConnectorTargeted("s3-1", ["box-2", "box-1"])
    assert exc.copier_ids == ["box-1", "box-2"]
    assert "delete those connectors first" in str(exc)


def _template(copy_target, *, immutable=("dest", "path")):
    return {
        "parameters": [
            {"name": "dest", "type": "text", "label": "Target"},
            {"name": "path", "type": "text", "label": "Path"},
            {
                "name": "mode",
                "type": "select",
                "label": "Mode",
                "options": [{"value": "a", "label": "A"}, {"value": "b", "label": "B"}],
            },
        ],
        "capabilities": ["poll"],
        "immutable_parameters": list(immutable),
        "copy_target": copy_target,
    }


def test_a_declared_copy_target_names_its_two_settings():
    declaration = declaration_of(_template({"connector": "dest", "prefix": "path"}), strict=True)
    assert declaration.copy_target == ct.CopyTarget("dest", "path")
    assert declaration.copy_target.of({"dest": " s3-1 ", "path": "p/"}) == ("s3-1", "p/")
    assert declaration.copy_target.of({}) == ("", "")
    assert declaration_of(_template(None), strict=True).copy_target is None


@pytest.mark.parametrize(
    ("copy_target", "immutable"),
    [
        (["dest", "path"], ("dest", "path")),
        ({"connector": "dest"}, ("dest", "path")),
        ({"connector": "dest", "prefix": "path", "extra": 1}, ("dest", "path")),
        ({"connector": "missing", "prefix": "path"}, ("dest", "path")),
        ({"connector": "mode", "prefix": "path"}, ("dest", "path", "mode")),
        ({"connector": "dest", "prefix": "path"}, ("dest",)),
        ({"connector": "dest", "prefix": "dest"}, ("dest", "path")),
    ],
)
def test_a_malformed_copy_target_is_refused_when_authored(copy_target, immutable):
    with pytest.raises(DeclarationError, match="copy_target"):
        declaration_of(_template(copy_target, immutable=immutable), strict=True)
    # Read paths stay lenient: the type reads as undeclared.
    assert not declaration_of(_template(copy_target, immutable=immutable)).declared


@pytest.mark.parametrize(
    "target",
    [
        _target(config={"bucketName": "m", "prefix": "", "iamRoleArn": "arn:aws:iam::2:role/r"}),
        _target(satellite_id="sat-1"),
    ],
)
def test_a_target_in_another_account_is_refused(target):
    with pytest.raises(ct.CopyTargetRefused) as info:
        _check(prefix="box/", target=target)
    assert info.value.code == "COPY_TARGET_ACCOUNT"
