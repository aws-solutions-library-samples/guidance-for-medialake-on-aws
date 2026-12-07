"""Per-stack shared CodeBuild service roles.

A ``codebuild.Project`` mints its own service role unless it is given one. Several
build stacks run two or more projects that need the same (or nearly the same)
permissions — the arm64 and x86 image builds, the S3 and TAMS connector builds —
so each pair carried two copies of one policy.

:func:`shared_codebuild_role` returns one role per stack per *key*. Projects pass it
as ``role=`` and keep granting through the project exactly as before
(``project.add_to_role_policy``, ``bucket.grant_read(project)``); those grants land
on the shared role, so the role holds the union of its projects' grants. Only give
two projects the same key when that union is acceptable for both.

The role is passed mutable on purpose: the CodeBuild L2 adds each project's own
log-group and report-group statements to it, which is what keeps them scoped to the
projects that use the role. That is fine for the handful of projects that share a
key; for dozens (the layer builds) use the prefix-scoped
``shared_layer_build_role`` instead, or the policy outgrows IAM's size limit.
"""

from __future__ import annotations

from aws_cdk import Stack
from aws_cdk import aws_iam as iam

from .._cdk import Construct


def shared_codebuild_role(scope: Construct, key: str, description: str) -> iam.Role:
    """The stack's shared CodeBuild service role for ``key``, created on first use."""
    stack = Stack.of(scope)
    construct_id = f"SharedCodeBuildRole{key}"
    existing = stack.node.try_find_child(construct_id)
    if existing is not None:
        return existing  # type: ignore[return-value]
    return iam.Role(
        stack,
        construct_id,
        assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"),
        description=description,
    )
