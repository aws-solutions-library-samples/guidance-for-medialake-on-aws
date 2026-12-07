"""The agents domain's error vocabulary and its HTTP mapping (Error, BR rules).

Every refusal raised in the domain is a ``FabricError`` whose ``code`` is a
FabricErrorCode or one of the shared_utilities codes the agents API allows, and whose
``http_status`` follows the agents API's responses unless the raiser says otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (_BACKEND / "src" / "agents", _BACKEND.parent / "layers" / "shared-utilities" / "python"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from domain.errors import (  # noqa: E402
    DEFAULT_HTTP_STATUS,
    FabricError,
    FabricErrorCode,
    ForbiddenError,
    NotFoundError,
    SharedErrorCode,
    UnprocessableError,
)


def test_shared_codes_match_the_shared_utilities_layer():
    """Each SharedErrorCode is spelled exactly as shared_utilities defines it."""
    import inspect
    import re

    from shared_utilities import exceptions
    from shared_utilities.exceptions import ErrorCodes

    # ErrorCodes, plus the codes the layer's exception classes raise directly.
    layer = {v for k, v in vars(ErrorCodes).items() if not k.startswith("_") and isinstance(v, str)}
    layer |= set(re.findall(r'error_code="([A-Z_]+)"', inspect.getsource(exceptions)))
    for code in SharedErrorCode:
        assert code.value in layer, code


def test_every_code_has_a_default_status():
    for code in (*FabricErrorCode, *SharedErrorCode):
        assert DEFAULT_HTTP_STATUS[code] in {400, 403, 404, 405, 409, 413, 422, 429, 503}, code


@pytest.mark.parametrize(
    ("error", "code", "status"),
    [
        (ForbiddenError(), SharedErrorCode.FORBIDDEN, 403),
        (NotFoundError(), SharedErrorCode.NOT_FOUND, 404),
        (UnprocessableError("bad", field="limits"), SharedErrorCode.UNPROCESSABLE_ENTITY, 422),
        (
            FabricError(FabricErrorCode.NO_HEALTHY_DEPLOYMENT),
            FabricErrorCode.NO_HEALTHY_DEPLOYMENT,
            503,
        ),
        (FabricError(FabricErrorCode.RUN_NOT_OPEN), FabricErrorCode.RUN_NOT_OPEN, 409),
        (FabricError(FabricErrorCode.MODEL_NOT_ALLOWED), FabricErrorCode.MODEL_NOT_ALLOWED, 422),
    ],
)
def test_default_status_per_code(error, code, status):
    assert error.code is code
    assert error.http_status == status


def test_explicit_status_details_and_retryable_win():
    err = FabricError(
        SharedErrorCode.SERVICE_UNAVAILABLE,
        "busy",
        http_status=503,
        details={"retryAfter": 2},
        retryable=True,
    )
    assert (err.http_status, err.details, err.retryable, err.message) == (
        503,
        {"retryAfter": 2},
        True,
        "busy",
    )
    assert UnprocessableError("bad", field="limits").details == {"field": "limits"}


def test_an_unknown_code_is_refused():
    with pytest.raises(TypeError):
        FabricError("NOT_A_CODE")  # type: ignore[arg-type]
