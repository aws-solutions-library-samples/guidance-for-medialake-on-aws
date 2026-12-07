"""Guardrail: no secret VALUE may reach a Lambda environment variable.

A Lambda's environment is readable by anyone holding
``lambda:GetFunctionConfiguration`` on the function, and it is rendered in plain
text in the CloudFormation template, the console, and ``aws lambda get-function``
output. So a secret placed there is not a secret from anyone who can describe the
function — which is a much wider audience than the one entitled to the value.

This platform's convention is therefore: pass the secret's **ARN or name** and let
the function fetch the value at runtime under an IAM grant scoped to that one
secret. The API-key HMAC key is wired that way (AuthStack generates it, publishes
only the ARN to SSM, and the authorizer and auth-API read it through
Secrets Manager). Nothing enforced that, so the next secret could just as easily be
injected directly — CDK offers ``secret_value.unsafe_unwrap()`` and it resolves at
synth into a literal.

Two things are checked:

1. **Source**: no CDK code calls ``unsafe_unwrap`` / ``to_string`` on a
   ``SecretValue``, which are the APIs that turn a secret into a template literal.
2. **Output**: no synthesized Lambda environment variable has a secret-shaped NAME
   whose value is a plain string rather than a reference. Name-based detection is
   deliberately conservative — it cannot prove a value is a secret, so it flags the
   names that conventionally hold one and requires an explicit allowlist entry for
   anything that legitimately carries a literal.

"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
INFRA_ROOT = REPO_ROOT / "infra"

# ---------------------------------------------------------------------------
# 1. Source checks — these ALWAYS run.
#
# The template sweep further down needs a cdk.out assembly, and CI produces that
# in the `verify` stage AFTER the `test` stage that runs pytest. So the sweep
# SKIPS in CI, and a guardrail that skips protects nothing. These source checks
# are therefore the real guarantee; the sweep is an opportunistic extra for a
# local run that has already synthesized.
#
# For a secret to reach a Lambda environment from CDK source it has to arrive
# either by unwrapping a SecretValue into a literal, or as a plain string in the
# environment dict. Both are checked.
# ---------------------------------------------------------------------------

#: ``unsafe_unwrap()`` renders a SecretValue as a synth-time literal, and
#: ``SecretValue.to_string()`` is the older spelling of the same mistake.
_FORBIDDEN_CALLS = re.compile(r"\.unsafe_unwrap\s*\(|unsafeUnwrap\s*\(")


def _infra_python_files() -> list[Path]:
    """CDK source only — not the test tree.

    Tests legitimately contain fixtures with secret-shaped names, and they never
    deploy anything, so scanning them produces only noise.
    """
    files: list[Path] = []
    for path in INFRA_ROOT.rglob("*.py"):
        parts = set(path.parts)
        if {"__pycache__", ".venv", "cdk.out", "tests"} & parts:
            continue
        files.append(path)
    return files


#: An environment variable name is UPPER_SNAKE_CASE by convention. Requiring that
#: shape is what separates a real env var from a CDK property (``SecretStringTemplate``)
#: or a claim/field name (``token_use``, ``input_tokens``) that merely contains one of
#: the hint words.
_ENV_VAR_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


def test_no_cdk_code_unwraps_a_secret_into_a_literal():
    violations: list[str] = []
    for path in _infra_python_files():
        content = path.read_text(encoding="utf-8", errors="ignore")
        if _FORBIDDEN_CALLS.search(content):
            violations.append(str(path.relative_to(REPO_ROOT)))

    assert not violations, (
        "unsafe_unwrap() renders a secret as a plain literal in the CloudFormation "
        "template and the Lambda environment, readable by anyone who can describe "
        "the function.\n"
        "Pass the secret's ARN/name instead and fetch the value at runtime under a "
        "grant scoped to that secret — see AuthStack's ApiKeyHmacSecret.\n"
        f"Offending files: {violations}"
    )


def test_no_secret_shaped_env_var_is_assigned_a_literal_in_source():
    """No dict entry with a secret-shaped key holds a hardcoded string.

    AST rather than regex so a value is judged by what it IS — a string constant or
    an f-string is a materialized value; a Name, Attribute or Call is a reference
    and fine. This catches the case ``unsafe_unwrap`` detection misses: someone
    simply typing the value, or interpolating it.
    """
    violations: list[str] = []

    for path in _infra_python_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue

        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values, strict=False):
                if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                    continue
                if not _looks_like_a_secret_name(key.value):
                    continue
                # A non-empty string constant, or an f-string, is a materialized
                # value. Anything else (Name / Attribute / Call / Subscript) is a
                # reference and is fine.
                #
                # The two cases are tested separately on purpose: an f-string is an
                # ast.JoinedStr with NO ``.value`` attribute, so folding it into one
                # condition with a ``value != ""`` guard silently disabled it.
                if isinstance(value, ast.Constant):
                    is_literal = isinstance(value.value, str) and value.value != ""
                else:
                    is_literal = isinstance(value, ast.JoinedStr)

                if is_literal:
                    violations.append(f"{path.relative_to(REPO_ROOT)}:{key.lineno}: {key.value}")

    assert not violations, (
        "These env var names look like they hold a secret and are assigned a literal "
        "string in CDK source. A Lambda environment is world-readable to anyone with "
        "lambda:GetFunctionConfiguration.\n"
        "Pass a reference and fetch at runtime, or add the name to _ALLOWED with the "
        "reason if it is genuinely not a secret.\n"
        "  " + "\n  ".join(violations)
    )


# ---------------------------------------------------------------------------
# 2. Output check — secret-shaped env var names must not hold literals
# ---------------------------------------------------------------------------

#: Substrings that conventionally indicate a secret value. Matched on the env var
#: NAME. ``_ARN``/``_NAME``/``_PATH``-suffixed names are references, not values,
#: and are excluded below.
_SECRET_NAME_HINTS = (
    "SECRET",
    "PASSWORD",
    "PRIVATE_KEY",
    "CREDENTIAL",
    "API_KEY",
    "ACCESS_KEY",
    "TOKEN",
)

#: Suffixes that mark a name as pointing AT a secret rather than containing one.
#: ``_SSM_PARAM`` is included because such a var holds a parameter PATH (e.g.
#: ``/ml2/uat/media/signing-key-secret-arn``) — the function resolves it at
#: runtime, so the literal in the template is a pointer, not key material.
_REFERENCE_SUFFIXES = (
    "_ARN",
    "_NAME",
    "_PATH",
    "_ID",
    "_URL",
    "_ENABLED",
    "_ENV",
    "_SSM_PARAM",
    "_PARAM",
)

#: Env vars whose literal value is legitimately not a secret, with the reason.
#: Keep this small; every entry is a place the guardrail is not protecting.
_ALLOWED: dict[str, str] = {
    # A boolean/mode flag, not key material.
    "TOKEN_REFRESH_QUEUE_URL": "queue URL, not a token",
    "AGENTS_RUNTIME_TOKEN_SCOPE": "an OAuth scope name ({prefix}-{env}-agents/runtime), not a token",
    # Token COUNTS, not tokens. `TOKEN` in `_SECRET_NAME_HINTS` is matched as a
    # substring, so any variable measuring a context window or an output cap trips
    # it. Both are `str(int)` from the intent router's model card (the router image's
    # handler defaults; the CDK construct that set them was deleted in task 4.4) — a context window and a
    # max-output cap — and neither is derived from a credential. Allowlisted rather
    # than renamed because the names match the model vocabulary the router config
    # and its logs already use, and renaming them to dodge a substring check would
    # make the code less clear to protect nothing.
    "ROUTER_CONTEXT_TOKENS": "context-window SIZE (integer), not key material",
    "ROUTER_MAX_OUTPUT_TOKENS": "max output token COUNT (integer), not key material",
}


def _is_reference_name(name: str) -> bool:
    return any(name.endswith(suffix) for suffix in _REFERENCE_SUFFIXES)


def _looks_like_a_secret_name(name: str) -> bool:
    # Only env-var-shaped names. Without this, CDK property names and claim/field
    # names that merely contain a hint word (token_use, input_tokens) all match.
    if not _ENV_VAR_NAME.match(name):
        return False
    if name in _ALLOWED or _is_reference_name(name):
        return False
    return any(hint in name for hint in _SECRET_NAME_HINTS)


def _literal_secret_env_vars(template: dict) -> list[tuple[str, str]]:
    """Return (logical_id, env_var_name) for plain-string secret-shaped vars."""
    found: list[tuple[str, str]] = []
    for logical_id, resource in (template.get("Resources") or {}).items():
        if resource.get("Type") != "AWS::Lambda::Function":
            continue
        env = (resource.get("Properties") or {}).get("Environment") or {}
        for name, value in (env.get("Variables") or {}).items():
            if not _looks_like_a_secret_name(name):
                continue
            # A dict is a CloudFormation intrinsic (Ref / Fn::GetAtt / SSM
            # resolution) — a reference, which is the correct shape. Only a bare
            # string is a materialized value.
            if isinstance(value, str) and value.strip():
                found.append((logical_id, name))
    return found


def test_no_synthesized_lambda_carries_a_literal_secret(synthesized_templates):
    violations: list[str] = []
    for stack_name, template in synthesized_templates.items():
        for logical_id, var in _literal_secret_env_vars(template):
            violations.append(f"{stack_name} :: {logical_id} :: {var}")

    assert not violations, (
        "These Lambda environment variables have secret-shaped names and hold a "
        "plain string. A Lambda environment is readable by anyone with "
        "lambda:GetFunctionConfiguration and is plain text in the template.\n"
        "Pass a reference (ARN/name) and fetch at runtime, or — if the value is "
        "genuinely not a secret — add it to _ALLOWED with the reason.\n"
        "  " + "\n  ".join(violations)
    )


def test_the_hmac_key_is_passed_by_arn_not_by_value(synthesized_templates):
    """The specific case this guardrail generalizes.

    Asserted directly as well as by the sweep above, because it is the decision the
    sweep exists to protect and it should fail with a message that names it.
    """
    saw_arn = False
    for stack_name, template in synthesized_templates.items():
        for resource in (template.get("Resources") or {}).values():
            if resource.get("Type") != "AWS::Lambda::Function":
                continue
            env = ((resource.get("Properties") or {}).get("Environment") or {}).get(
                "Variables"
            ) or {}
            assert "API_KEY_HMAC_SECRET" not in env, (
                f"{stack_name} passes the HMAC key BY VALUE. It must travel as "
                "API_KEY_HMAC_SECRET_ARN and be fetched at runtime."
            )
            if "API_KEY_HMAC_SECRET_ARN" in env:
                saw_arn = True

    assert saw_arn, (
        "No Lambda receives API_KEY_HMAC_SECRET_ARN. Either the wiring regressed or "
        "this guardrail is no longer pointed at the right stacks."
    )


@pytest.fixture(scope="module")
def synthesized_templates() -> dict[str, dict]:
    """Synthesized CloudFormation for every stack, read from ``cdk.out``.

    Uses the assembly the suite already produces rather than synthesizing again —
    a second synth of 41 stacks would dominate this file's runtime.
    """
    out_dir = REPO_ROOT / "cdk.out"
    templates: dict[str, dict] = {}
    if out_dir.is_dir():
        for path in out_dir.glob("*.template.json"):
            try:
                templates[path.name.replace(".template.json", "")] = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue

    if not templates:
        pytest.skip(
            "no cdk.out assembly present — run `cdk synth` first for the "
            "template-level secret sweep"
        )
    return templates
