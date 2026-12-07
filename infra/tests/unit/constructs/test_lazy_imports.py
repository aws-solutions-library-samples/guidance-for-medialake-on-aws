"""The ``constructs`` package's lazy-import table names only constructs that exist and are used."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

import constructs as local_constructs

INFRA = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("name", sorted(local_constructs._LAZY_IMPORTS))
def test_every_lazy_import_resolves(name):
    module_path, attr = local_constructs._LAZY_IMPORTS[name]
    module = importlib.import_module(module_path, local_constructs.__name__)
    assert hasattr(module, attr), f"{name} -> {module_path}.{attr} does not exist"


def test_the_unused_notification_api_construct_is_gone():
    """NotificationApi had no caller and documented a /notifications/send contract
    (service-to-service, IAM auth) that is not the live one; NotificationsApiServiceStack
    serves the notification routes."""
    assert "NotificationApi" not in local_constructs._LAZY_IMPORTS
    assert "NotificationApiProps" not in local_constructs._LAZY_IMPORTS
    assert not (INFRA / "constructs/domain/notification_api.py").exists()
