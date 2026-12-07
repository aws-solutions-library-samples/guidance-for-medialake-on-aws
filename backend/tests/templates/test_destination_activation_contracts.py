"""An activation body must match the route model it is posted to.

The import's destination table carries literal request bodies for activation calls.
Those bodies are validated by the *target domain's* request model, which forbids
extras — so a field renamed in that domain turns every activation into a 4xx that
only shows up as a half-imported resource. It did: renaming the prompt version's
`changelog` to `release_notes` (R3, one release vocabulary) left the import posting
`changelog`, so imported prompts stayed drafts and every pipeline that resolved
`promptId@latest` failed with "Prompt not found".

"""

from __future__ import annotations

from pathlib import Path


def _activation_bodies() -> dict[str, dict]:
    from infra.destinations import DESTINATION_SPECS  # noqa: PLC0415

    out = {}
    for key, dest in DESTINATION_SPECS.items():
        body = getattr(dest, "activate_body", None)
        if body:
            out[str(key)] = body
    return out


def test_the_prompt_activation_body_matches_the_publish_route_model() -> None:
    bodies = _activation_bodies()
    prompt_bodies = [b for k, b in bodies.items() if "prompt" in k.lower()]
    assert prompt_bodies, f"no prompt activation body found in {sorted(bodies)}"
    for body in prompt_bodies:
        assert set(body) == {"release_notes"}, body


def _prompts_publish_model():
    """The prompts domain's own model, loaded by path.

    Not by import name: several domains define a ``PublishVersionRequest`` and each
    domain puts its own ``src/<domain>`` on ``sys.path``, so an import here resolves
    to whichever ran first — the connectors one, whose contract is different.
    """
    import importlib.util  # noqa: PLC0415
    import sys  # noqa: PLC0415

    path = Path(__file__).resolve().parents[2] / "src" / "prompts" / "api" / "models.py"
    spec = importlib.util.spec_from_file_location("_prompts_api_models_for_contract", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.PublishVersionRequest


def test_the_prompt_activation_body_is_accepted_by_the_real_route_model() -> None:
    """Validate the literal body against the route's model, not a copy of it."""
    model = _prompts_publish_model()
    for key, body in _activation_bodies().items():
        if "prompt" in key.lower():
            model.model_validate(body)  # raises on an unknown or missing field
