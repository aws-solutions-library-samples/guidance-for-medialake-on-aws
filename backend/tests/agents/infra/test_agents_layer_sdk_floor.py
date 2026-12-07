"""The agents domain layer ships its own boto3.

The Lambda managed runtime's botocore rejects CreateApiKeyCredentialProvider's
``apiKeySecretSource`` / ``apiKeySecretConfig`` client-side
(ParamValidationError: "Missing required parameter apiKey"), so every MCP
server registration with a key failed with a 502. The domain-search layer
solved the same lag by pinning boto3 in its layer; the agents layer must too,
at a version whose model has the BYOS fields.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

_REPO = Path(__file__).resolve().parents[4]
_FLOOR = (1, 43, 46)  # the backend's locked botocore, which has the BYOS fields


def test_the_agents_layer_pins_an_sdk_with_byos_fields():
    deps = tomllib.loads((_REPO / "layers" / "domain-agents" / "pyproject.toml").read_text())[
        "project"
    ]["dependencies"]
    pins = [d for d in deps if re.match(r"boto3\s*>=", d)]
    assert pins, "domain-agents must pin boto3 (the runtime's SDK is too old)"
    version = tuple(int(p) for p in re.search(r">=\s*([0-9.]+)", pins[0]).group(1).split(".")[:3])
    assert version >= _FLOOR


def test_the_floor_has_the_fields():
    import boto3

    model = boto3.client("bedrock-agentcore-control", region_name="us-east-1").meta.service_model
    members = model.operation_model("CreateApiKeyCredentialProvider").input_shape.members
    assert {"apiKeySecretSource", "apiKeySecretConfig"} <= set(members)
