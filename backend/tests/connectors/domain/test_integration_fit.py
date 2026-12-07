"""Does an integration fit what a connector's ``integration_reference`` parameter asks?"""

from __future__ import annotations

from connectors.domain.integration_fit import (
    IntegrationFit,
    IntegrationRequirement,
    integration_requirements,
    misfit,
)
from shared_utilities.parameters import Parameter
from tests._support.connector_templates import template


def _params(*raw: dict) -> list[Parameter]:
    return [Parameter.model_validate({"label": p["name"], **p}) for p in raw]


def test_requirements_come_from_integration_reference_parameters_only():
    params = _params(
        {
            "name": "store",
            "type": "integration_reference",
            "provider": "acme",
            "auth_methods": ["api_key"],
            "integration_type": "storage_connector",
        },
        {"name": "label", "type": "text"},
        {"name": "extra", "type": "integration_reference"},
    )
    found = integration_requirements(params, {"store": " i-1 ", "label": "x", "extra": None})
    assert found == [
        IntegrationRequirement(
            field="store",
            integration_id="i-1",
            provider="acme",
            auth_methods=("api_key",),
            integration_type="storage_connector",
        )
    ]


def test_an_array_valued_reference_yields_one_requirement_per_id():
    params = _params({"name": "stores", "type": "integration_reference"})
    found = integration_requirements(params, {"stores": ["a", "b", ""]})
    assert [r.integration_id for r in found] == ["a", "b"]


def test_misfit_checks_only_what_the_declaration_states_and_the_service_reports():
    loose = IntegrationRequirement(field="store", integration_id="i")
    assert misfit(loose, IntegrationFit(provider="anything", auth_method="api_key")) is None
    strict = IntegrationRequirement(
        field="store",
        integration_id="i",
        provider="acme",
        auth_methods=("oauth2_client_credentials",),
        integration_type="storage_connector",
    )
    assert misfit(strict, IntegrationFit()) is None  # nothing reported, nothing judged
    assert (
        misfit(strict, IntegrationFit(provider="ACME", auth_method="OAUTH2_CLIENT_CREDENTIALS"))
        is None
    )
    assert "'acme'" in misfit(strict, IntegrationFit(provider="other"))
    assert "oauth2_client_credentials" in misfit(
        strict, IntegrationFit(provider="acme", auth_method="api_key")
    )
    assert "'storage_connector'" in misfit(
        strict, IntegrationFit(provider="acme", integration_type="inference_provider")
    )


def test_the_tams_template_narrows_its_store_to_an_oauth_client_credentials_tams_integration():
    declared = template("tams", "1.0.0")["parameters"]
    (requirement,) = integration_requirements(_params(*declared), {"integrationId": "i"})
    assert requirement.provider == "tams"
    assert requirement.auth_methods == ("oauth2_client_credentials",)
    assert requirement.integration_type == "storage_connector"
