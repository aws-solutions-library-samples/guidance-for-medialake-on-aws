"""Names for IAM managed policies that must keep a predictable name.

A ``ManagedPolicy`` description (and path, and name) cannot be updated in place: CloudFormation
creates a replacement first and deletes the old policy afterwards. A fixed
``ManagedPolicyName`` therefore makes any description edit fail the stack update with
``A policy called X already exists``.

Rule for new policies: give a ManagedPolicy NO fixed name, and read its ``managed_policy_arn``.
Only when something must compute the name without the object (a deny pattern, a runtime
Lambda), use :func:`replacement_safe_policy_name`: the physical name carries a digest of the
description, so an edit changes the name and the replacement never collides.
``infra/tests/test_managed_policy_names.py`` enforces this rule.
"""

import hashlib

#: IAM caps a managed policy name at 128 characters.
_MAX_LENGTH = 128
_DIGEST_LENGTH = 8


def replacement_safe_policy_name(base: str, description: str) -> str:
    """``{base}-{digest of description}``; changes whenever the description does."""
    digest = hashlib.sha256(description.encode("utf-8")).hexdigest()[:_DIGEST_LENGTH]
    name = f"{base}-{digest}"
    if len(name) > _MAX_LENGTH:
        raise ValueError(f"managed policy name exceeds {_MAX_LENGTH} characters: {name}")
    return name
