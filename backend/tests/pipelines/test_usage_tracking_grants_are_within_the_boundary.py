"""The two IAM copies `pipeline-usage-tracking` needs must agree.

Pipeline-role permissions are written down TWICE: the inline policy the provisioner attaches
per pipeline (`backend/src/pipelines/infra/provisioner.py`) and the permissions BOUNDARY the
service stack sets (`infra/stacks/pipelines_service_stack.py`). The boundary is a ceiling,
so an action granted inline but absent from the boundary is capped away.

**That failure is silent and it looks like someone else's bug.** The node reports
`history_unreadable` with an `AccessDeniedException` naming an action the inline policy
demonstrably allows, which sends a reader to the provisioner — the one file where nothing is
wrong. This gate compares the two files directly so the pair cannot drift.

Read as SOURCE TEXT rather than by importing either module: the provisioner needs the
pipelines domain on `sys.path` and the stack needs aws-cdk, and neither is available to the
other's suite. Reading the files is also what makes this a check on the files rather than on
whatever a fixture constructed.

"""

from __future__ import annotations

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PROVISIONER = _REPO_ROOT / "backend/src/pipelines/infra/provisioner.py"
_BOUNDARY = _REPO_ROOT / "infra/stacks/pipelines_service_stack.py"

#: The actions the node needs, and the ONLY ones this change added to the pipeline role.
#:
#: Both are read-only and both are scoped to resources the role could already act on —
#: `states:GetExecutionHistory` to the same `pipeline-*` executions it can already
#: `DescribeExecution`, and `lambda:GetFunctionConfiguration` to the same `pipe-*` functions
#: it can already `InvokeFunction`. Listed here so a future widening has to edit this list
#: on purpose rather than arriving as a diff nobody reads.
REQUIRED_ACTIONS = (
    "states:GetExecutionHistory",
    "lambda:GetFunctionConfiguration",
)


def test_both_files_exist_where_this_gate_expects_them():
    """A move would otherwise make this pass by finding nothing to compare."""
    assert _PROVISIONER.is_file(), _PROVISIONER
    assert _BOUNDARY.is_file(), _BOUNDARY


def test_the_inline_policy_grants_every_action_the_node_needs():
    source = _PROVISIONER.read_text(encoding="utf-8")
    for action in REQUIRED_ACTIONS:
        assert f'"{action}"' in source, (
            f"{action} is not granted in the pipeline role's inline policy, so "
            "pipeline-usage-tracking cannot price a run at all."
        )


#: The boundary statement the pipeline ROLE is bounded by.
#:
#: Scoped to this sid on purpose. A bare substring search over the file is a FALSE GREEN:
#: `pipelines_service_stack.py` also grants `states:GetExecutionHistory` to the execution-
#: event processor Lambda and to the pipelines API, so deleting the grant from the boundary
#: left the naive check passing. Verified — removing it from `AllowStateMachineExecution`
#: did not fail this file until the search was narrowed.
_BOUNDARY_SID = "AllowStateMachineExecution"
#: The lambda read shares the invoke statement (same `pipe-*` resource), which keeps the
#: boundary under the managed-policy size quota.
_LAMBDA_CONFIG_SID = "AllowInvokeNodeLambdas"


def _statement_body(source: str, sid: str) -> str:
    """The text of the PolicyStatement carrying ``sid``, from the sid to the next one."""
    start = source.find(f'sid="{sid}"')
    assert start != -1, f"no PolicyStatement with sid={sid!r}"
    nxt = source.find("sid=", start + 1)
    return source[start : nxt if nxt != -1 else len(source)]


def test_the_boundary_permits_the_history_read_in_the_ROLE_boundary_statement():
    body = _statement_body(_BOUNDARY.read_text(encoding="utf-8"), _BOUNDARY_SID)

    assert '"states:GetExecutionHistory"' in body, (
        "states:GetExecutionHistory is granted inline but missing from the "
        f"{_BOUNDARY_SID} boundary statement, so it is capped away. The node then reports "
        "AccessDenied for an action the inline policy allows, which points a reader at the "
        "provisioner — the one file where nothing is wrong. Other statements in this file "
        "grant the same action to DIFFERENT principals and do not raise this ceiling."
    )


def test_the_boundary_permits_the_lambda_config_read():
    body = _statement_body(_BOUNDARY.read_text(encoding="utf-8"), _LAMBDA_CONFIG_SID)

    assert '"lambda:GetFunctionConfiguration"' in body


def test_both_scope_the_lambda_read_to_the_pipe_namespace():
    """Not `*`. The role may already invoke `pipe-*`; describing the same set adds no
    reach, and widening to every function in the account would."""
    for path in (_PROVISIONER, _BOUNDARY):
        source = path.read_text(encoding="utf-8")
        index = source.find("GetFunctionConfiguration")
        assert index != -1, path
        window = source[index : index + 600]
        assert "-pipe-*" in window, (
            f"{path.name} does not scope lambda:GetFunctionConfiguration to the pipe-* "
            "namespace within 600 characters of the action"
        )


def test_the_history_read_is_scoped_to_pipeline_executions():
    """The execution ARN pattern, so a pipeline can read its own history and nothing
    else."""
    for path in (_PROVISIONER, _BOUNDARY):
        source = path.read_text(encoding="utf-8")
        index = source.find("GetExecutionHistory")
        assert index != -1, path
        window = source[max(0, index - 400) : index + 900]
        assert ":execution:" in window, (
            f"{path.name} does not scope states:GetExecutionHistory to execution ARNs "
            "within the surrounding statement"
        )
