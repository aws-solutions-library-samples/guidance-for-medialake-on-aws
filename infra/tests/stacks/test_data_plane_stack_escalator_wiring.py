"""DataPlaneStack construction-order guard for the DLQ escalator.

Every DataPlaneStack test in ``test_data_plane_stack.py`` (11) and
``test_data_plane_stack_properties.py`` (4) is quarantined, and
``test_audit_service_stack.py`` (6) — the only other module that builds this
stack — is quarantined too. So nothing in the suite constructs DataPlaneStack.
That is how an ordering bug reached a deploy: ``NeptuneAnalyticsGraph`` (now ``NeptuneGraphPlatform``) was
handed ``escalator_function_arn=self._dlq_escalator.function_arn`` while the
escalator was still created ~85 lines *below* that call, and every ``cdk synth``
died with ``AttributeError: 'DataPlaneStack' object has no attribute
'_dlq_escalator'``. The unit suite stayed green throughout.

This guard is deliberately **static** rather than synth-based. Reviving the
quarantined fixtures is blocked on a harness problem, not a stack problem:
DataPlaneStack declares asset paths relative to the repo root, pytest runs with
the working directory at ``infra/``, so assets resolve to ``infra/infra/...``
and construction dies with ``Cannot find asset at``. A ``chdir`` cannot fix it
from inside a fixture because the jsii child process inherits its working
directory when ``aws_cdk`` is first imported, long before any fixture runs.

Parsing the module with ``ast`` sidesteps all of that and targets the defect
class exactly: an attribute on ``self`` consumed before it is assigned. It needs
no AWS credentials, no synth, and no config file, so it cannot rot the way the
quarantined tests did.
"""

import ast
from pathlib import Path

import pytest

_STACK_SOURCE = Path(__file__).resolve().parents[2] / "stacks" / "data_plane_stack.py"

#: Attributes created in ``DataPlaneStack.__init__`` and consumed by constructs
#: built later in the same constructor. Each must be assigned before first use.
#: ``_dlq_escalator`` is read by the Neptune queues; ``_platform_dlq_events_table``
#: is read by the escalator itself.
ORDER_SENSITIVE_ATTRIBUTES = (
    "_dlq_escalator",
    "_platform_dlq_events_table",
)


def _init_body() -> ast.FunctionDef:
    """Return the ``__init__`` of ``DataPlaneStack``."""
    tree = ast.parse(_STACK_SOURCE.read_text())
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "DataPlaneStack":
            for item in node.body:
                if isinstance(item, ast.FunctionDef) and item.name == "__init__":
                    return item
            pytest.fail("DataPlaneStack has no __init__")
    pytest.fail("DataPlaneStack class not found in data_plane_stack.py")


def _first_assignment_line(init: ast.FunctionDef, attribute: str) -> int | None:
    """Line of the first ``self.<attribute> = ...`` in ``init``."""
    lines = [
        node.lineno
        for node in ast.walk(init)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Attribute)
        and target.attr == attribute
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
    ]
    return min(lines) if lines else None


def _first_load_line(init: ast.FunctionDef, attribute: str) -> int | None:
    """Line of the first ``self.<attribute>`` READ in ``init``."""
    lines = [
        node.lineno
        for node in ast.walk(init)
        if isinstance(node, ast.Attribute)
        and node.attr == attribute
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
        and isinstance(node.ctx, ast.Load)
    ]
    return min(lines) if lines else None


@pytest.fixture(scope="module")
def init() -> ast.FunctionDef:
    return _init_body()


@pytest.mark.parametrize("attribute", ORDER_SENSITIVE_ATTRIBUTES)
class TestAssignedBeforeUse:
    """``cdk synth`` is the only other thing that checks this."""

    def test_attribute_is_assigned(self, init: ast.FunctionDef, attribute: str):
        assert _first_assignment_line(init, attribute) is not None, (
            f"self.{attribute} is never assigned in DataPlaneStack.__init__"
        )

    def test_assignment_precedes_first_use(self, init: ast.FunctionDef, attribute: str):
        """The exact check that would have caught the shipped AttributeError."""
        assigned = _first_assignment_line(init, attribute)
        used = _first_load_line(init, attribute)
        if used is None:
            pytest.skip(f"self.{attribute} is not read inside __init__")
        assert assigned is not None and assigned < used, (
            f"self.{attribute} is read at line {used} but not assigned until "
            f"{assigned}. DataPlaneStack.__init__ runs top to bottom, so every "
            f"cdk synth raises AttributeError here. Move the assignment above "
            f"its first consumer."
        )


class TestEscalatorStillWiredIntoNeptune:
    """The wiring itself, so the ordering guard cannot pass vacuously."""

    def test_neptune_receives_the_escalator_arn(self, init: ast.FunctionDef):
        """If this stops being true the ordering test above proves nothing.

        Before an earlier change every dead-letter queue in the platform had zero
        consumers — a message that exhausted its retries expired after 14 days
        with no record it had existed. The Neptune queues are part of that fleet.
        """
        source = _STACK_SOURCE.read_text()
        assert "escalator_function_arn=self._dlq_escalator.function_arn" in source, (
            "DataPlaneStack no longer passes the escalator ARN to its queues"
        )

    def test_escalator_reads_the_failed_message_store(self, init: ast.FunctionDef):
        source = _STACK_SOURCE.read_text()
        assert "dlq_events_table=self._platform_dlq_events_table.table" in source, (
            "the escalator is no longer wired to the failed-message store"
        )
