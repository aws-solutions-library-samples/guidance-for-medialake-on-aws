"""Every Lambda function gets the same AWS SDK retry policy, sized to its timeout.

``SdkRetryDefaults`` (``constructs/compute/sdk_retry.py``) sets ``AWS_RETRY_MODE``
and ``AWS_MAX_ATTEMPTS`` on every function in the app. Bulk pipeline deploys
failed with IAM ``Throttling: Rate exceeded (reached max retries: 2)`` under the
SDK default of 3 attempts; this checks the synthesized output, nested stacks
included, so a function built a new way cannot slip past the aspect.

The two variables add at most 39 bytes to an environment. Measured on a test deployment
(2026-11-16, 410 functions) the largest deployed environment was 3,225 bytes,
against Lambda's 4,096.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from constants import Lambda
from tests.test_ssm_deploy_order import _synthesize_app


@pytest.fixture(scope="module")
def functions(tmp_path_factory) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(stack/logical id, function properties, template parameters) for every function."""
    _manifest, outdir = _synthesize_app(tmp_path_factory.mktemp("sdk_retry"))
    out = []
    for template_file in Path(outdir).glob("*.template.json"):
        template = json.loads(template_file.read_text())
        parameters = template.get("Parameters") or {}
        for lid, resource in (template.get("Resources") or {}).items():
            if resource["Type"] == "AWS::Lambda::Function":
                out.append((f"{template_file.name}/{lid}", resource["Properties"], parameters))
    assert len(out) > 100, "the synthesized app has fewer functions than expected"
    return out


def test_every_function_has_the_retry_policy_for_its_timeout(functions):
    wrong = []
    for name, props, _ in functions:
        env = (props.get("Environment") or {}).get("Variables") or {}
        expected = Lambda.sdk_retry_env(props.get("Timeout"))
        got = {k: env.get(k) for k in expected}
        if got != expected:
            wrong.append(f"{name}: {got} (expected {expected})")
    assert not wrong, "functions without the SDK retry policy:\n" + "\n".join(wrong[:20])


def test_in_request_functions_get_the_short_budget(functions):
    """An API function retrying for the background budget would outlive API Gateway."""
    for name, props, _ in functions:
        timeout = props.get("Timeout") or 3
        if timeout <= 35:
            env = props["Environment"]["Variables"]
            assert env["AWS_MAX_ATTEMPTS"] == str(Lambda.SDK_MAX_ATTEMPTS_IN_REQUEST), name


@pytest.mark.parametrize(
    ("timeout", "attempts"),
    [(None, "4"), (3, "4"), (35, "4"), (60, "4"), (61, "8"), (300, "8"), (900, "8")],
)
def test_attempts_follow_the_timeout(timeout, attempts):
    assert Lambda.sdk_retry_env(timeout) == {
        "AWS_RETRY_MODE": "standard",
        "AWS_MAX_ATTEMPTS": attempts,
    }


def test_runtime_policy_matches_the_cdk_policy():
    """Provisioners use shared_utilities.sdk_retry for runtime-created functions; it must
    stay identical to Lambda.sdk_retry_env, or two functions with the same timeout would
    retry differently depending on who created them."""
    import importlib.util

    path = (
        Path(__file__).resolve().parents[2]
        / "layers/shared-utilities/python/shared_utilities/sdk_retry.py"
    )
    spec = importlib.util.spec_from_file_location("_runtime_sdk_retry", path)
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
    for timeout in (None, 1, 3, 35, 59, 60, 61, 120, 300, 900):
        assert runtime.sdk_retry_env(timeout) == Lambda.sdk_retry_env(timeout), timeout
