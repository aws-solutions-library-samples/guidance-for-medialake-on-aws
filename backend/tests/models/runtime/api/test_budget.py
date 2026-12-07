"""The ML-007 budget in previews and confirmations."""

from __future__ import annotations

import pytest

from . import flows as f


def test_a_soft_breach_needs_acknowledge_budget_breach(
    invoke,
    runtime_api,
    worker,
    builds,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    # The fake prices no MOSS instance, so the projected spend cannot be shown under the limit.
    monkeypatch.setenv("MODELS_RUNTIME_BUDGET_SOFT_USD", "100")
    p = f.create_preview(invoke)
    assert p["status"] == "applicable" and "BUDGET_SOFT_BREACH" in p["warnings"], p
    refused = f.install(invoke, preview_id=p["previewId"])
    assert (refused["statusCode"], refused["body"]["error"]["code"]) == (
        409,
        "BUDGET_ACK_REQUIRED",
    )
    ok = f.install(
        invoke, key="idem-install-2", preview_id=p["previewId"], acknowledgeBudgetBreach=True
    )
    assert ok["statusCode"] == 202, ok


def test_a_hard_limit_refuses_the_preview(
    invoke,
    runtime_api,
    monkeypatch: pytest.MonkeyPatch,  # noqa: ANN001
) -> None:
    monkeypatch.setenv("MODELS_RUNTIME_BUDGET_HARD_USD", "100")
    p = f.create_preview(invoke)
    assert p["status"] == "refused" and p["refusal"]["code"] == "BUDGET_EXCEEDED", p


def test_without_a_budget_nothing_is_checked(invoke, runtime_api) -> None:  # noqa: ANN001
    p = f.create_preview(invoke)
    assert "BUDGET_SOFT_BREACH" not in p["warnings"] and p["status"] == "applicable"
