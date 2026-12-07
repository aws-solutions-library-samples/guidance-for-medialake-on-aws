"""The overview projection must include every attribute the overview FOLD reads.

## Why this file exists

Whole-draft regeneration added ``domain/view_overview._rebuild_refusal``, which reads ``generation_answers``
to tell "this view has a recipe" from "its provenance claims one and the answers are gone".
``ViewsRepository._OVERVIEW_ATTRIBUTES`` is a ``ProjectionExpression`` ALLOWLIST, and nobody
added ``generation_answers`` to it.

The consequence was invisible to every existing test and unmistakable on a deployment: the
fold saw a rebuildable provenance and no answers, so it returned ``answers-unavailable`` for
**every wizard- and AI-generated view**, and the management surface told an author that a view
the wizard had created minutes earlier "was made before the platform started recording how" —
while ``POST /entity-views/{id}/rebuild`` happily accepted a rebuild for the same view,
because a point read returns the whole row.

Nothing caught it because every unit test for the fold builds its input dict by hand, and a
hand-built row has whatever the test needs. The projection lives one layer down, and no test
crossed both. That is the epic's own rule A6-1 — *a fixture invented beside its reader proves
only that the reader is self-consistent* — arriving for the fifth time, in the one shape rule
A6-9 was written about: two readers of one fact, disagreeing.

## Why the guard is written this way

A row-shaped assertion would not have helped: the bug is an ABSENCE, and a fixture cannot be
absent-by-accident the way a projection can. So this reads the FOLD'S SOURCE for the
attributes it actually accesses and requires the allowlist to cover them. When someone adds a
``row.get("something_new")`` to the fold, this fails and names the attribute — which is the
only moment the omission is cheap to fix.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

from entities.domain import view_overview
from entities.infra.views_repository import ViewsRepository


def _attributes_read_by(module) -> set[str]:
    """Every string literal passed to a ``.get(...)`` in the module's fold functions.

    Deliberately coarse: it over-collects rather than under-collects, because a guard that
    misses a reader is the thing this file exists to prevent. Non-row readers are excluded by
    ``_NOT_ROW_ATTRIBUTES`` below, explicitly and with a reason each.
    """
    tree = ast.parse(Path(inspect.getfile(module)).read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            found.add(node.args[0].value)
    return found


#: Keys the fold reads off something that is NOT a projected view row. Each needs a reason,
#: because an entry added without one is how a real omission gets waved through.
_NOT_ROW_ATTRIBUTES = frozenset(
    {
        # Flag dicts nested inside the FLAGS row's own `flags` list, not row attributes.
        "kind",
        "severity",
        "message",
        "count",
        # The Templates currency answer (SourceUpdateAvailability), a different object entirely.
        "template_id",
        "version",
        "currency",
        "state",
        "source_state",
        # The entity-type projection, read from the types catalog and not this table.
        "display_name",
        "origin",
        "type_origin",
        "presentation",
        # Wizard-row members reached through the row's own `answers` map.
        "answers",
        "priorities",
        "startingPoint",
        "kind_",
    }
)


class TestTheOverviewProjectionCoversItsFold:
    def test_generation_answers_is_projected(self):
        """The specific omission, named. `_rebuild_refusal` cannot answer without it.

        Kept as its own row rather than only relying on the general guard below, because this
        is the one that shipped and a named test says what broke.
        """
        assert "generation_answers" in ViewsRepository._OVERVIEW_ATTRIBUTES

    def test_generation_provenance_is_projected(self):
        """Its partner. The pair is what makes the refusal a three-way answer rather than a
        boolean, and projecting one without the other is exactly the defect."""
        assert "generation_provenance" in ViewsRepository._OVERVIEW_ATTRIBUTES

    def test_every_row_attribute_the_fold_reads_is_projected(self):
        """The drift guard.

        Fails with the attribute's NAME when a future fold reads something the projection
        leaves out — which is the moment it costs one line to fix, rather than after a deploy
        where the symptom is a plausible-sounding sentence about the wrong thing.

        Scoped to SNAKE_CASE names, because a DynamoDB attribute on this table is snake_case
        by convention while the camelCase keys the fold also reads belong to wire objects. A
        snake_case name that is deliberately not a row attribute goes in
        ``_NOT_ROW_ATTRIBUTES`` with its reason.
        """
        projected = set(ViewsRepository._OVERVIEW_ATTRIBUTES)
        read = _attributes_read_by(view_overview) - _NOT_ROW_ATTRIBUTES
        snake_case = {name for name in read if name.islower()}
        missing = snake_case - projected

        assert not missing, (
            "domain/view_overview.py reads row attributes the overview projection omits: "
            f"{sorted(missing)}. Add them to ViewsRepository._OVERVIEW_ATTRIBUTES, or add "
            "them to _NOT_ROW_ATTRIBUTES here with the reason they are not view-row "
            "attributes."
        )

    def test_the_projection_still_excludes_the_body(self):
        """The counterweight. The projection exists to keep a whole-partition read off the
        bodies, so a guard that only ever ADDS attributes needs something pulling the other
        way. `definition` is the attribute whose inclusion would undo the point.
        """
        assert "definition" not in ViewsRepository._OVERVIEW_ATTRIBUTES


class TestTheDomainReadsOneBaseUrl:
    """No module here may reintroduce a per-service endpoint variable.

    ``shared_utilities.service_urls`` owns the shared API base URL. This domain used to
    declare its own ``SCHEMA_SERVICE_ENDPOINT`` / ``MODELS_SERVICE_ENDPOINT`` /
    ``TEMPLATES_SERVICE_ENDPOINT``, three names carrying ONE value — the stack set all of
    them to the same expression — which asserted there were three endpoints behind three
    seams when there has only ever been one REST API.

    ``infra/tests/test_service_url_consolidation.py`` is the platform-wide guard and the
    authority. This one exists because that guard lives in a different suite that a backend
    change does not run: a new gateway added here would pass every test this domain has and
    fail in CI, and the failure would name a file two directories away.
    """

    #: The names retired by the consolidation. Kept as fragments so this file does not itself
    #: trip the platform guard's string scan.
    _RETIRED = (
        "SCHEMA_SERVICE" + "_ENDPOINT",
        "MODELS_SERVICE" + "_ENDPOINT",
        "TEMPLATES_SERVICE" + "_ENDPOINT",
        "MODELS_SERVICE" + "_URL",
    )

    def test_no_entities_module_declares_a_per_service_endpoint_variable(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[3] / "src" / "entities"
        offenders: list[str] = []
        for path in sorted(root.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            hits = [name for name in self._RETIRED if name in text]
            if hits:
                offenders.append(f"{path.relative_to(root)}: {', '.join(hits)}")

        assert not offenders, (
            "these modules name a retired per-service endpoint variable: "
            + "; ".join(offenders)
            + ". Read the base URL through `shared_utilities.service_urls` "
            "(`get_base_url` / `base_url_configured`) and build the path from it."
        )

    def test_the_gateways_resolve_through_service_urls(self):
        """The counterweight: a guard that only forbids names would also pass if every
        gateway stopped resolving a base URL at all."""
        from pathlib import Path

        root = Path(__file__).resolve().parents[3] / "src" / "entities"
        expected = {
            "infra/model_gateway.py",
            "infra/templates_gateway.py",
            "infra/entity_type_authority.py",
            "workers/project_read_plane/capabilities_gateway.py",
        }
        for rel in sorted(expected):
            text = (root / rel).read_text(encoding="utf-8")
            assert "shared_utilities.service_urls" in text, (
                f"{rel} no longer resolves its base URL through service_urls"
            )
        # The artifact reads go through the shared schema client, which resolves the base
        # URL through service_urls itself.
        adapter = (root / "infra/schema_validator_adapter.py").read_text(encoding="utf-8")
        assert "shared_utilities.schema_client" in adapter
