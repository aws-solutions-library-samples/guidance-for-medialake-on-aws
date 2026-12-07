"""Guardrail: Cognito groups are not part of authorization, anywhere.

Cognito groups are pool-wide names shared by every tenant. While they were an
authorization input, membership of a group named after a system team gave that
team's access in every tenant (ML-001). Teams now live in Teams rows per tenant,
a member's baseline access is their role, and the platform plane is a direct
grant. Nothing creates, joins or reads groups.

This scans source text (Python and TypeScript, comments and docstrings
excluded) under backend/src, the shared layer and infra for:

* reading the ``cognito:groups`` claim;
* Cognito group API calls (create, add, remove, list members, list a user's
  groups) and the matching IAM actions;
* CDK resources that create groups or attach users to them.
"""

from __future__ import annotations

import io
import pathlib
import re
import tokenize

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
ROOTS = ("backend/src", "layers/shared-utilities/python", "infra")
SKIP_PARTS = {
    ".venv",
    "venv",
    "site-packages",
    "__pycache__",
    "node_modules",
    "tests",
    "__tests__",
    "cdk.out",
    "quarantine",
}

FORBIDDEN = {
    "reads the cognito:groups claim": re.compile(r"""["']cognito:groups["']"""),
    "calls a Cognito group API": re.compile(
        r"\b(admin_add_user_to_group|admin_remove_user_from_group|admin_list_groups_for_user"
        r"|list_users_in_group|adminAddUserToGroup|adminRemoveUserFromGroup"
        r"|AdminAddUserToGroupCommand|CreateGroupCommand)\b"
        r"|cognito[^\n]{0,40}\bcreate_group\b"
    ),
    "grants a Cognito group IAM action": re.compile(
        r"cognito-idp:(AdminAddUserToGroup|AdminRemoveUserFromGroup|AdminListGroupsForUser"
        r"|CreateGroup|DeleteGroup|UpdateGroup|GetGroup|ListGroups|ListUsersInGroup)\b"
    ),
    "creates a Cognito group resource": re.compile(
        r"\b(CfnUserPoolGroup|CfnUserPoolUserToGroupAttachment|UserPoolGroup)\b"
    ),
}


def _files() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for root in ROOTS:
        for pattern in ("**/*.py", "**/*.ts"):
            for path in (REPO_ROOT / root).glob(pattern):
                rel = path.relative_to(REPO_ROOT)
                if SKIP_PARTS.isdisjoint(rel.parts) and not path.name.endswith(".d.ts"):
                    out.append(path)
    return sorted(out)


def _python_code(source: str) -> str:
    """The source with comments and docstrings blanked (string literals kept)."""
    out: list[str] = []
    prev_type = tokenize.INDENT
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError):
        return source
    for tok in tokens:
        if tok.type == tokenize.COMMENT:
            continue
        # A string statement directly after an INDENT/NEWLINE is a docstring.
        if tok.type == tokenize.STRING and prev_type in (
            tokenize.INDENT,
            tokenize.NEWLINE,
            tokenize.DEDENT,
            tokenize.NL,
        ):
            prev_type = tok.type
            continue
        out.append(tok.string)
        if tok.type not in (tokenize.NL, tokenize.COMMENT):
            prev_type = tok.type
    return " ".join(out)


def _ts_code(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", " ", source, flags=re.S)
    return re.sub(r"//[^\n]*", " ", source)


def _violations(path: pathlib.Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    code = _python_code(text) if path.suffix == ".py" else _ts_code(text)
    return [label for label, pattern in FORBIDDEN.items() if pattern.search(code)]


FILES = _files()


def test_the_scan_sees_the_authorization_code():
    rels = {p.relative_to(REPO_ROOT).as_posix() for p in FILES}
    for expected in (
        "backend/src/auth/custom_authorizer/avp_client.py",
        "backend/src/auth/post_authentication/handler.py",
        "layers/shared-utilities/python/shared_utilities/middleware.py",
        "backend/src/shared-node/utilities/src/request-context.ts",
        "infra/stacks/auth_stack.py",
        "infra/stacks/initial_user_stack.py",
    ):
        assert expected in rels, expected


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.relative_to(REPO_ROOT).as_posix())
def test_no_cognito_groups(path: pathlib.Path):
    problems = _violations(path)
    assert not problems, (
        f"{path.relative_to(REPO_ROOT)} {', '.join(problems)}. Cognito groups are pool-wide "
        "names shared by every tenant and are not authorization: use the member's role, "
        "Teams rows (custom:teams) or a direct permission-set grant."
    )


def test_the_detector_flags_each_pattern(tmp_path):
    samples = {
        "a.py": "def f(claims):\n    return claims.get('cognito:groups')\n",
        "b.py": "def f(c):\n    c.admin_add_user_to_group(GroupName='x')\n",
        "c.py": "ACTIONS = ['cognito-idp:AdminAddUserToGroup']\n",
        "d.py": "from aws_cdk import aws_cognito as c\nc.CfnUserPoolGroup(None, 'G')\n",
        "e.ts": "const g = claims['cognito:groups'];\n",
    }
    for name, body in samples.items():
        path = tmp_path / name
        path.write_text(body)
        assert _violations(path), name


def test_comments_and_docstrings_are_not_flagged(tmp_path):
    path = tmp_path / "ok.py"
    path.write_text(
        '"""Groups (``cognito:groups``) are never read."""\n'
        "# admin_add_user_to_group used to live here\n"
        "def f():\n"
        '    """CfnUserPoolGroup is gone."""\n'
        "    return 1\n"
    )
    assert _violations(path) == []
