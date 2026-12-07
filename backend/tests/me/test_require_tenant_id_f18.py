"""No handler may substitute the phantom ``"default"`` tenant.

``ctx.tenant_id or "default"`` appeared at 32 call sites across me / users /
media. ``default`` is not a registered tenant, so an empty context would have
read from and written to a shared ``TENANT#default`` partition — and media
would have minted CloudFront cookies for it. The middleware already fails
closed before any handler runs, so this is defence in depth: the helper raises
401 and the pattern is forbidden repo-wide.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from shared_utilities.exceptions import UnauthorizedError
from shared_utilities.request_context import (
    RequestContext,
    clear_request_context,
    require_tenant_id,
    set_request_context,
)

_SRC = Path(__file__).resolve().parents[2] / "src"
_PATTERN = re.compile(r"""tenant_id\s+or\s+["']default["']""")


@pytest.fixture(autouse=True)
def _clean_context():
    clear_request_context()
    yield
    clear_request_context()


class TestRequireTenantId:
    def test_returns_the_tenant_from_an_explicit_context(self):
        assert require_tenant_id(RequestContext(tenant_id="t-1", user_id="u")) == "t-1"

    def test_falls_back_to_the_ambient_context(self):
        set_request_context(RequestContext(tenant_id="t-ambient", user_id="u"))
        assert require_tenant_id() == "t-ambient"

    @pytest.mark.parametrize("empty", ["", "   ", None])
    def test_empty_tenant_is_401_not_default(self, empty):
        with pytest.raises(UnauthorizedError) as exc:
            require_tenant_id(RequestContext(tenant_id=empty, user_id="u"))
        assert exc.value.status_code == 401
        assert "default" not in str(exc.value)

    def test_unset_ambient_context_is_401(self):
        with pytest.raises(UnauthorizedError):
            require_tenant_id()


def test_no_handler_falls_back_to_the_default_tenant():
    """Repo-wide guardrail over backend/src (tests and vendored envs excluded)."""
    offenders: list[str] = []
    for path in _SRC.rglob("*.py"):
        parts = set(path.parts)
        if ".venv" in parts or "tests" in parts or "node_modules" in parts:
            continue
        if _PATTERN.search(path.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(str(path.relative_to(_SRC)))
    assert offenders == [], f'`tenant_id or "default"` fallback found in: {offenders}'
