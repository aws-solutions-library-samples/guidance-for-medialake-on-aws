"""api.caller_proof_required: the services that must send a caller proof.

, section 5.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from config.models.merged_models import ApiSection


def test_every_service_is_required_by_default():
    assert ApiSection().caller_proof_required == ["*"]


def test_a_service_can_be_exempted_from_star():
    section = ApiSection(caller_proof_required=["*", "!connector-worker"])
    assert section.caller_proof_required == ["*", "!connector-worker"]


def test_an_empty_list_turns_requiring_off():
    assert ApiSection(caller_proof_required=[]).caller_proof_required == []


def test_the_phase_1_services_can_be_required():
    section = ApiSection(caller_proof_required=["agents-run-contract", "agents-api"])
    assert section.caller_proof_required == ["agents-run-contract", "agents-api"]


def test_pipeline_node_can_be_required():
    # A later stage binds it: the proven pipeline role's tag is the tenant.
    assert ApiSection(caller_proof_required=["pipeline-node"]).caller_proof_required == [
        "pipeline-node"
    ]


def test_any_service_id_can_be_required():
    # Section 9: every other service binds to a tagged platform role.
    assert ApiSection(caller_proof_required=["asset-service"]).caller_proof_required == [
        "asset-service"
    ]


def test_a_malformed_service_id_is_refused():
    with pytest.raises(ValidationError):
        ApiSection(caller_proof_required=["Asset Service,1"])
