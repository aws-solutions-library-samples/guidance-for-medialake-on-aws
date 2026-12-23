# ruff: noqa: F811 — `started` is a fixture imported from the hydration route suite
"""Routes see the models an import gathers from everything it creates.

A preview lists a model a pulled-in dependency needs, against that dependency. A submit
whose plan needs one model at ranges no version satisfies is refused before a job exists
(``TEMPLATE-036``). Hydration refuses any plan with a model (``TEMPLATE-004``), which
covers a model that arrives through a dependency publish of the entry could not see.
"""

from __future__ import annotations

import pytest

from .test_hydration_route import _hydrate, started  # noqa: F401 — started is a fixture
from .test_preview_routes import _repo

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"


def _seed_pipeline(resource_id: str, *, models=(), depends_on=None) -> None:
    from domain.manifests import ModelRequirementDecl
    from domain.models import StandaloneResourceRecord, StandaloneResourceRoot

    repo = _repo()
    repo.put_standalone_root(
        StandaloneResourceRoot(
            standalone_resource_id=resource_id, name=resource_id, kind="pipeline"
        )
    )
    repo.put_standalone_release(
        StandaloneResourceRecord(
            standalone_resource_id=resource_id,
            resource_version="1.0.0",
            kind="pipeline",
            model_requirements=[
                ModelRequirementDecl(model_id=m, version_range=r) for m, r in models
            ],
            dependency_targets=(
                [{"type": "depends_on", "target": depends_on, "version_range": None, "ref": None}]
                if depends_on
                else []
            ),
        )
    )


def _call(invoke, claims, verb: str, resource_id: str = "consumer"):
    return invoke(
        "POST",
        f"/templates/resources/{resource_id}/releases/1.0.0/{verb}",
        claims=claims(tenant=TENANT, permissions="templates:import"),
        body={},
    )


def test_a_preview_lists_the_models_a_pulled_in_dependency_needs(invoke, claims) -> None:
    _seed_pipeline("producer", models=[("whisper", ">=1.0.0 <2.0.0")])
    _seed_pipeline("consumer", depends_on="producer")
    resp = _call(invoke, claims, "preview")
    assert resp["statusCode"] == 200, resp["body"]
    plan = resp["body"]["data"]["plan"]
    (model,) = plan["modelRequirements"]
    assert (model["modelId"], model["requiredBy"]) == ("whisper", ["producer"])
    models = {r["resourceLogicalId"]: r["models"] for r in plan["resources"]}
    assert models == {"consumer": ["whisper"], "producer": ["whisper"]}
    assert plan["modelBlockers"] == []


def test_a_submit_whose_models_cannot_all_be_met_is_refused_before_a_job(
    invoke, claims, started
) -> None:
    _seed_pipeline("producer", models=[("whisper", "^2.0.0")])
    _seed_pipeline("consumer", models=[("whisper", "^1.0.0")], depends_on="producer")

    preview = _call(invoke, claims, "preview")["body"]["data"]
    (blocker,) = preview["plan"]["modelBlockers"]
    assert blocker["modelId"] == "whisper"
    assert preview["installation"]["executable"] is False

    resp = _call(invoke, claims, "import")
    assert resp["statusCode"] == 409, resp["body"]
    assert resp["body"]["error"]["code"] == "TEMPLATE-036"
    assert "^1.0.0 by consumer" in resp["body"]["error"]["message"]
    assert started == []


def test_hydration_refuses_an_entry_whose_dependency_needs_a_model(invoke, started) -> None:
    _seed_pipeline("producer", models=[("whisper", ">=1.0.0 <2.0.0")])
    _seed_pipeline("consumer", depends_on="producer")
    resp = _hydrate(invoke, plane="resource", entry_id="consumer", version="1.0.0")
    assert resp["statusCode"] == 400, resp["body"]
    assert resp["body"]["error"]["code"] == "TEMPLATE-004"
    assert "whisper" in resp["body"]["error"]["message"]
    assert started == []
