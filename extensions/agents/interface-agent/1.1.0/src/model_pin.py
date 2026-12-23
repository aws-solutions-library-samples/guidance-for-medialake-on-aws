"""Refuse any model outside the run's pinned profile ((a) stand-in).

The IAM ceiling that would keep the runtime role to registered models is
deferred (ISPEC "Deferred"); until it lands this check is the control. The run
context's ``model`` pins a profile: its provider model and, in order, its
fallbacks. Nothing else is invoked.
"""

from __future__ import annotations

from typing import Any


class ModelNotPinned(PermissionError):
    """The requested model is not the run's pinned profile or a fallback."""


def allowed_model_ids(model: dict[str, Any]) -> list[str]:
    """The provider model ids the run may invoke, primary first."""
    primary = model.get("providerModelId")
    ids = [primary] if primary else []
    ids.extend(m for m in model.get("fallbackProviderModelIds") or [] if m and m not in ids)
    return ids


def enforce_pinned_model(model: dict[str, Any], requested: str) -> str:
    """Answer ``requested`` when the pinned profile allows it, else raise."""
    if requested not in allowed_model_ids(model or {}):
        raise ModelNotPinned("the model is not the run's pinned profile or one of its fallbacks")
    return requested
