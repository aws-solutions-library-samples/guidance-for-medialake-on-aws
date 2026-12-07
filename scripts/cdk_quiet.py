#!/usr/bin/env python3
"""Run ``cdk`` while filtering out known false-positive jsii deprecation warnings.

These specific warnings are emitted by aws-cdk-lib **internals**, not by Media Lake
code, and cannot be suppressed from user-land. They are tracked upstream:

  * TableGrantsProps#encryptedResource / #policyResource
      -> emitted by ``TableV2.grant*`` / ``DynamoEventSource`` internally.
      -> https://github.com/aws/aws-cdk/issues/37221  (still open)
  * FunctionOptions#logRetention
      -> emitted by the ``custom_resources.Provider`` / ``AwsCustomResource``
         framework Lambdas, even when we pass an explicit ``log_group``.
      -> https://github.com/aws/aws-cdk/issues/28931

Only these exact deprecation blocks are dropped. Every other line — including any
NEW or real deprecation warning — is passed through unchanged, so this filter does
not hide genuine issues. The wrapped ``cdk`` exit code is preserved.

Usage:
    python3 scripts/cdk_quiet.py synth [cdk args...]
    python3 scripts/cdk_quiet.py diff  [cdk args...]

To temporarily see everything (including the false positives), run ``cdk`` directly.
"""

from __future__ import annotations

import re
import subprocess
import sys

# Fully-qualified jsii names of the deprecation warnings confirmed to originate
# inside aws-cdk-lib (not from this repo). Keep this list tight: anything not
# listed here is intentionally left visible.
FALSE_POSITIVE_FQNS: tuple[str, ...] = (
    "aws-cdk-lib.aws_dynamodb.TableGrantsProps#encryptedResource",
    "aws-cdk-lib.aws_dynamodb.TableGrantsProps#policyResource",
    "aws-cdk-lib.aws_lambda.FunctionOptions#logRetention",
)

# jsii deprecation blocks start with this header and always end with this sentence.
_HEADER = re.compile(r"^\[WARNING\]\s+(\S+)\s+is deprecated\.")
_SENTINEL = "This API will be removed in the next major release."


def _is_false_positive_header(line: str) -> bool:
    match = _HEADER.match(line)
    return bool(match) and any(match.group(1).startswith(fqn) for fqn in FALSE_POSITIVE_FQNS)


def main() -> int:
    process = subprocess.Popen(  # noqa: S603 - args are the trusted cdk CLI + caller flags
        ["cdk", *sys.argv[1:]],  # noqa: S607 - resolve cdk from PATH, same as a direct call
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    assert process.stderr is not None
    skipping = False
    for line in process.stderr:
        if skipping:
            # Drop every line of the offending block up to and including its sentinel.
            if _SENTINEL in line:
                skipping = False
            continue
        if _is_false_positive_header(line):
            skipping = True
            continue
        sys.stderr.write(line)
        sys.stderr.flush()

    return process.wait()


if __name__ == "__main__":
    sys.exit(main())
