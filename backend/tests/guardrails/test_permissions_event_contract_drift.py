"""Anti-drift guardrail: the permissions change-propagation
**contract** cannot silently diverge between the two places it is declared.

The event vocabulary is the propagation contract. Its ``detail_type`` list is
duplicated between:

  * domain → ``backend/src/permissions/domain/events.py``
             (the ``detail_type`` / ``source`` literals on the 7 event
             dataclasses — what the service actually **emits**)
  * infra  → ``infra/constructs/domain/permissions_service.py``
             (the ``detail_type`` list on ``PermissionSetEventsRule``, source
             ``media-lake.permissions`` — what EventBridge actually **routes**
             to the resolution worker)

If a new event type is added to the dataclasses but not the rule (or vice
versa), the contract drifts: an *emitted-but-unrouted* event would never reach
the worker (fail-closed hole — a principal silently stranded stale), or a
*routed-but-never-emitted* detail-type would be dead config. This guardrail
asserts the two sets are **exactly equal**, and that every event class shares
the single ``media-lake.permissions`` source the rule filters on.

Following the guardrail house style
(``test_system_set_seed_domain_registry_integrity.py``): the domain events are
introspected from the real dataclasses; the infra rule — a package-relative CDK
construct that cannot be imported without the whole ``aws_cdk`` app graph — is
**AST-scanned** from source by its construct id, so neither side's list is
duplicated in this test (duplication would defeat the anti-drift purpose). A
test-of-the-test injects a bogus/missing detail-type and proves the assertion
has teeth.

"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import pathlib

import pytest

from tests.guardrails._permissions_domain import load_events

events_module = load_events()

# parents[3] is the repository root (backend/tests/guardrails/<file>).
REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

_PERMISSIONS_SERVICE = REPO_ROOT / "infra/constructs/domain/permissions_service.py"

_EXPECTED_SOURCE = "media-lake.permissions"
_RULE_CONSTRUCT_ID = "PermissionSetEventsRule"


# ---------------------------------------------------------------------------
# Domain side — introspect the real event dataclasses (no duplication).
# ---------------------------------------------------------------------------


def _domain_event_classes() -> list[type]:
    """Every permissions domain event dataclass defined in ``events.py``."""
    classes = []
    for _name, obj in inspect.getmembers(events_module, inspect.isclass):
        # Only classes DEFINED in events.py (not imported), that are dataclasses
        # carrying a ``detail_type`` field — i.e. the event contract.
        if obj.__module__ != events_module.__name__:
            continue
        if not dataclasses.is_dataclass(obj):
            continue
        field_names = {f.name for f in dataclasses.fields(obj)}
        if "detail_type" in field_names and "source" in field_names:
            classes.append(obj)
    return classes


def _field_default(cls: type, field_name: str) -> str:
    for f in dataclasses.fields(cls):
        if f.name == field_name:
            return f.default  # type: ignore[return-value]
    raise AssertionError(f"{cls.__name__} has no {field_name!r} field")


def _domain_detail_types() -> set[str]:
    return {_field_default(cls, "detail_type") for cls in _domain_event_classes()}


def _domain_sources() -> set[str]:
    return {_field_default(cls, "source") for cls in _domain_event_classes()}


# ---------------------------------------------------------------------------
# Infra side — AST-scan the CDK rule by construct id (no duplication, no import
# of the whole aws_cdk app graph).
# ---------------------------------------------------------------------------


def _string_list(node: ast.AST) -> list[str]:
    """Extract a list/tuple of string literal constants from an AST node."""
    assert isinstance(node, ast.List | ast.Tuple), f"expected a list literal, got {type(node)}"
    values: list[str] = []
    for elt in node.elts:
        assert isinstance(elt, ast.Constant) and isinstance(elt.value, str), (
            f"non-string literal in list: {ast.dump(elt)}"
        )
        values.append(elt.value)
    return values


def _find_rule_event_pattern(source: str, construct_id: str) -> ast.Call:
    """Return the ``events.EventPattern(...)`` Call for the given rule id."""
    tree = ast.parse(source)
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        # Match events.Rule(self, "<construct_id>", ...) or the app-bus helper
        # app_bus_rule(...), which takes the same arguments (EventsV2 or classic).
        func = call.func
        is_rule = (isinstance(func, ast.Attribute) and func.attr == "Rule") or (
            isinstance(func, ast.Name) and func.id == "app_bus_rule"
        )
        if not is_rule:
            continue
        has_id = any(
            isinstance(arg, ast.Constant) and arg.value == construct_id for arg in call.args
        )
        if not has_id:
            continue
        for kw in call.keywords:
            if kw.arg == "event_pattern" and isinstance(kw.value, ast.Call):
                return kw.value
    raise AssertionError(
        f"could not find events.Rule({construct_id!r}) with an event_pattern in {source[:0]}"
        f"{_PERMISSIONS_SERVICE}"
    )


def _rule_pattern_values(construct_id: str) -> tuple[list[str], list[str]]:
    """Return (detail_types, sources) declared on the given rule's pattern."""
    source = _PERMISSIONS_SERVICE.read_text()
    pattern = _find_rule_event_pattern(source, construct_id)
    detail_types: list[str] | None = None
    sources: list[str] | None = None
    for kw in pattern.keywords:
        if kw.arg == "detail_type":
            detail_types = _string_list(kw.value)
        elif kw.arg == "source":
            sources = _string_list(kw.value)
    assert detail_types is not None, "rule event_pattern has no detail_type list"
    assert sources is not None, "rule event_pattern has no source list"
    return detail_types, sources


# ---------------------------------------------------------------------------
# The guardrail.
# ---------------------------------------------------------------------------


def test_loader_found_the_event_classes() -> None:
    """Sanity: introspection actually found the event dataclasses (no vacuous pass).

    The events.py file declares 7 event classes; if this drops we have loaded
    the wrong module or the dataclass shape changed.
    """
    classes = _domain_event_classes()
    assert len(classes) == 7, (
        f"expected 7 permissions event dataclasses, found {len(classes)}: "
        f"{sorted(c.__name__ for c in classes)}"
    )


def test_domain_detail_types_exactly_match_the_cdk_rule() -> None:
    """The emitted detail-types and the routed detail-types must be identical."""
    domain = _domain_detail_types()
    rule_detail_types, _sources = _rule_pattern_values(_RULE_CONSTRUCT_ID)
    rule = set(rule_detail_types)

    assert domain == rule, (
        "Permissions event-contract drift between the domain event dataclasses "
        "and the CDK PermissionSetEventsRule.\n"
        f"  domain (events.py detail_type literals): {sorted(domain)}\n"
        f"  infra  ({_RULE_CONSTRUCT_ID} detail_type): {sorted(rule)}\n"
        f"  emitted-but-unrouted (never reach worker): {sorted(domain - rule)}\n"
        f"  routed-but-never-emitted (dead config):    {sorted(rule - domain)}\n"
        "Add the new event type in BOTH events.py AND permissions_service.py."
    )


def test_cdk_rule_detail_types_have_no_duplicates() -> None:
    """A duplicated detail-type in the rule would mask a missing one under set()."""
    rule_detail_types, _sources = _rule_pattern_values(_RULE_CONSTRUCT_ID)
    assert len(rule_detail_types) == len(set(rule_detail_types)), (
        f"duplicate detail-type in {_RULE_CONSTRUCT_ID}: {sorted(rule_detail_types)}"
    )


def test_single_source_contract() -> None:
    """All event classes and the rule agree on the one ``media-lake.permissions`` source."""
    domain_sources = _domain_sources()
    assert domain_sources == {_EXPECTED_SOURCE}, (
        f"event dataclasses declare unexpected source(s): {sorted(domain_sources)}"
    )
    _detail_types, rule_sources = _rule_pattern_values(_RULE_CONSTRUCT_ID)
    assert set(rule_sources) == {_EXPECTED_SOURCE}, (
        f"{_RULE_CONSTRUCT_ID} filters unexpected source(s): {sorted(rule_sources)}"
    )


# ---------------------------------------------------------------------------
# Test-of-the-test (A2-2): the equality assertion has teeth on injected drift.
# ---------------------------------------------------------------------------


class TestOfTheTest:
    def test_missing_detail_type_would_fail_equality(self) -> None:
        """Drop one routed detail-type → emitted-but-unrouted → sets differ."""
        domain = _domain_detail_types()
        rule_detail_types, _ = _rule_pattern_values(_RULE_CONSTRUCT_ID)
        broken_rule = set(rule_detail_types) - {"PermissionSetUpdated"}
        assert domain != broken_rule, (
            "removing a routed detail-type must break equality (else a dropped "
            "route would silently pass)"
        )

    def test_extra_detail_type_would_fail_equality(self) -> None:
        """Add a bogus emitted detail-type → routed-but-never-emitted → sets differ."""
        domain = _domain_detail_types() | {"PermissionSetTeleported"}
        rule_detail_types, _ = _rule_pattern_values(_RULE_CONSTRUCT_ID)
        assert domain != set(rule_detail_types)

    def test_ast_scanner_reads_the_real_rule(self) -> None:
        """The AST scanner returns the concrete, non-empty routed list (not a stub)."""
        rule_detail_types, rule_sources = _rule_pattern_values(_RULE_CONSTRUCT_ID)
        assert "PermissionSetUpdated" in rule_detail_types
        assert rule_sources == [_EXPECTED_SOURCE]

    def test_unknown_rule_id_raises(self) -> None:
        """Scanning a non-existent rule id fails loudly rather than passing empty."""
        with pytest.raises(AssertionError):
            _rule_pattern_values("NoSuchRule")
