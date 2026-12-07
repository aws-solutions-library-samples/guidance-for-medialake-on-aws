"""Agents pricing worker — re-prices unpriced cost facts.

The hourly worker refreshes the price projection from the models service: an unpriced fact is
re-priced with the current rates; a fact still unpriced 7 days after it occurred
is marked ``price-unavailable``, is not retried again, and fires a metric/alarm.
What matters: a fact that can now be priced is priced, a young unpriced fact is
retried, and an old one is given up on exactly once.

"""

from __future__ import annotations

import importlib.util
import sys
from decimal import Decimal
from pathlib import Path

import pytest

_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "pricing_worker"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        f"agents_pricing_worker_{name}", _WORKER / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def logic():
    module = _load("logic")
    try:
        yield module
    finally:
        sys.modules.pop("agents_pricing_worker_logic", None)


def _fact(**overrides):
    fact = {
        "fact_id": "f-1",
        "tenant_id": "t-1",
        "provider_model_id": "anthropic.claude",
        "input_tokens": 1000,
        "output_tokens": 500,
        "occurred_at": "2026-10-01T00:00:00Z",
        "price_status": "unpriced",
    }
    fact.update(overrides)
    return fact


class TestRepriceDecision:
    def test_a_fact_that_can_now_be_priced_is_priced(self, logic) -> None:
        priced = {"cost": Decimal("0.5"), "currency": "USD", "rate_version": "v2"}
        decision = logic.decide_reprice(
            _fact(), priced=priced, now="2026-10-02T00:00:00Z", retention_days=7
        )
        assert decision.action == "price"
        assert decision.cost == Decimal("0.5")
        assert decision.currency == "USD"
        assert decision.rate_version == "v2"

    def test_a_young_unpriced_fact_is_retried(self, logic) -> None:
        """Still no rate, 1 day old — leave it unpriced for the next run."""
        decision = logic.decide_reprice(
            _fact(), priced=None, now="2026-10-02T00:00:00Z", retention_days=7
        )
        assert decision.action == "retry"

    def test_an_old_unpriced_fact_is_marked_price_unavailable(self, logic) -> None:
        """7 days after it occurred, give up exactly once."""
        decision = logic.decide_reprice(
            _fact(), priced=None, now="2026-10-09T00:00:00Z", retention_days=7
        )
        assert decision.action == "price_unavailable"

    def test_exactly_at_the_boundary_is_given_up(self, logic) -> None:
        decision = logic.decide_reprice(
            _fact(), priced=None, now="2026-10-08T00:00:00Z", retention_days=7
        )
        assert decision.action == "price_unavailable"


class TestHandler:
    @pytest.fixture
    def handler_module(self):
        logic_module = _load("logic")
        saved = sys.modules.get("logic")
        sys.modules["logic"] = logic_module
        try:
            module = _load("handler")
            yield module
        finally:
            sys.modules.pop("agents_pricing_worker_handler", None)
            sys.modules.pop("agents_pricing_worker_logic", None)
            if saved is not None:
                sys.modules["logic"] = saved
            else:
                sys.modules.pop("logic", None)

    def test_handler_refreshes_the_projection(
        self, handler_module, monkeypatch, lambda_context
    ) -> None:
        ran: list = []
        monkeypatch.setattr(handler_module, "_reprice_unpriced", lambda: ran.append("reprice"))
        result = handler_module.handler({}, lambda_context)
        assert ran == ["reprice"]
        assert result["status"] == "ok"

    def test_reprice_real_path_reads_due_pointer_and_clears_it(
        self, handler_module, agents_backend, monkeypatch
    ) -> None:
        """The REAL reprice path reads the unpriced due pointer from the moto table.

        Writes an unpriced cost fact through the committed repository — which
        creates the ``FABRIC#DUE#UNPRICED`` pointer — then drives ``_reprice_
        unpriced`` with a priced result (the models-service call stubbed). The handler reads
        the due pointer, loads the fact, prices it and CLEARS the pointer, which
        is the production state change that removes it from the sweep.
        """
        from decimal import Decimal

        from infra.cost_facts_repository import CostFactsRepository

        from shared_utilities.cost import CostDimension, CostFact

        repo = CostFactsRepository(table=agents_backend, ttl_days=7)
        fact = CostFact.unpriced(
            tenant_id="t-1",
            dimension=CostDimension.MODEL_TOKENS,
            source_service="agents",
            provider="bedrock",
            resource_id="anthropic.claude",
            region="us-east-1",
            quantity={"input_tokens": 1000, "output_tokens": 500},
            caller_context={"agent_id": "a-1", "turn_id": "turn-1"},
            work_id="work-1",
            occurred_at="2026-10-01T00:00:00Z",
        )
        assert repo.put_fact(fact) is True
        # The unpriced write created exactly one due pointer.
        assert len(repo.due_unpriced()) == 1

        # Point the handler's repo + pricing at this moto table / a stub price.
        monkeypatch.setattr(handler_module, "_repo", lambda: repo)
        monkeypatch.setattr(
            handler_module,
            "_price_fact",
            lambda f: {"cost": Decimal("0.5"), "currency": "USD", "rate_version": "v1"},
        )
        handler_module._reprice_unpriced()
        # The fact is now priced, so its due pointer is gone (not re-swept).
        assert repo.due_unpriced() == []
        # And the fact itself carries the price, in the same write.
        stored = repo.get_facts("t-1", [fact.fact_id])[0]
        assert stored["cost"]["status"] == "PRICED"
        assert stored["cost"]["amount"] == Decimal("0.5")
        assert stored["price_status"] == "priced"

        # A redelivered re-price changes nothing: the fact is already priced.
        assert (
            repo.record_price(
                "t-1",
                fact.fact_id,
                fact.occurred_at,
                amount=Decimal("9"),
                currency="USD",
                rate_version=None,
            )
            is False
        )
        assert repo.get_facts("t-1", [fact.fact_id])[0]["cost"]["amount"] == Decimal("0.5")
        # Nor can a priced fact be marked price-unavailable afterwards.
        assert repo.mark_price_unavailable("t-1", fact.fact_id, fact.occurred_at) is False

    def test_an_old_unpriced_fact_is_marked_price_unavailable(
        self, handler_module, agents_backend, monkeypatch
    ) -> None:
        """Past the retention, the fact is given up on once, in one write."""
        from infra.cost_facts_repository import CostFactsRepository

        from shared_utilities.cost import CostDimension, CostFact

        repo = CostFactsRepository(table=agents_backend, ttl_days=7)
        fact = CostFact.unpriced(
            tenant_id="t-1",
            dimension=CostDimension.MODEL_TOKENS,
            source_service="agents",
            provider="bedrock",
            resource_id="anthropic.claude",
            region="us-east-1",
            quantity={"input_tokens": 10, "output_tokens": 5},
            caller_context={"agent_id": "a-1", "turn_id": "turn-2"},
            work_id="work-2",
            occurred_at="2020-01-01T00:00:00Z",
        )
        repo.put_fact(fact)
        monkeypatch.setattr(handler_module, "_repo", lambda: repo)
        monkeypatch.setattr(handler_module, "_price_fact", lambda f: None)
        handler_module._reprice_unpriced()
        assert repo.due_unpriced() == []
        stored = repo.get_facts("t-1", [fact.fact_id])[0]
        assert stored["price_status"] == "price-unavailable"
        assert stored["cost"]["status"] != "PRICED"

    def test_reprice_clears_pointer_for_a_vanished_fact(
        self, handler_module, agents_backend, monkeypatch
    ) -> None:
        """A due pointer whose fact is gone (TTL-expired) is dropped, not retried."""
        from infra.cost_facts_repository import CostFactsRepository

        repo = CostFactsRepository(table=agents_backend, ttl_days=7)
        # Write a dangling pointer with no backing fact.
        repo._put_unpriced_pointer("t-1", "ghost", "2026-10-01T00:00:00Z")
        assert len(repo.due_unpriced()) == 1
        monkeypatch.setattr(handler_module, "_repo", lambda: repo)
        handler_module._unpriced_facts()
        assert repo.due_unpriced() == []
