"""agent-task binds its AWS Region.

The import-time Step Functions client takes the module's resolved REGION, so the
node imports the same way in a hermetic build or test process (no AWS_REGION) as
in Lambda, where AWS_REGION supplies the same value.
"""

from __future__ import annotations

import importlib
import sys


def test_the_step_functions_client_uses_the_module_region(monkeypatch):
    monkeypatch.delenv("AWS_REGION", raising=False)
    monkeypatch.delenv("AWS_DEFAULT_REGION", raising=False)
    sys.modules.pop("handler", None)
    module = importlib.import_module("handler")
    assert module.REGION == "us-east-1"
    assert module.sfn_client.meta.region_name == module.REGION


def test_a_lambda_region_is_used(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "eu-west-1")
    sys.modules.pop("handler", None)
    module = importlib.import_module("handler")
    assert module.sfn_client.meta.region_name == "eu-west-1"
    sys.modules.pop("handler", None)
