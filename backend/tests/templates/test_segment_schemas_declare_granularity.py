"""A shipped segment-plane schema must declare a `granularityPolicy`, or it cannot import.

`SCHEMA-046` refuses a segment-plane major that declares none — "the policy decides WHICH
DOCUMENTS EXIST, so a lane without one has its retrieval grain left to inference"
(`schema.api.routes.block_versions`). What makes the omission expensive is WHERE the
refusal lands.

A schema import makes three calls: `POST /schemas/blocks`, then
`POST /schemas/blocks/{id}/versions`, then publish — `templates.infra.destinations` splits
the flat body between them. SCHEMA-046 comes from the SECOND, by which time the block
exists and HAS TAKEN THE NAMESPACE. So the symptom is not a validation message about a
missing field; it is an orphaned block holding a lane:

    schemas created blk-bb5654e8-b2a5-4c8b-ac1e-3408b5944f4f but seeding its first
    version failed (422): SCHEMA-046. The resource exists and holds its name.
    · TEMPLATE-024

A retry collides on the namespace until that block is removed, so recovery needs a manual
deletion in the target deployment.

THIS WAS PREDICTED IN WRITING AND HAPPENED ANYWAY. The release notes of an earlier repair
named the lanes still carrying the omission, observing that the refusal had never been seen
on them only because nothing produced them yet. The episodic scene pipeline became the
first producer of `structure.scenes` and the prediction held, at the cost of a failed
import and an orphaned block in a live deployment.

A prediction in a release note is not a guard. This is the guard.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SCHEMAS = _REPO_ROOT / "extensions" / "templates" / "resources" / "schemas"

#: Segment schemas shipping without a policy when this guard was written. MAY SHRINK,
#: NEVER GROW — same discipline as `KNOWN_FAILING` in `scripts/ci/backend-domain-tests.sh`.
#:
#: Every entry is un-importable TODAY and will fail exactly as `scene-segment-schema` once
#: did, after creating a block that takes its namespace. They are recorded rather than
#: fixed because the policy is a judgement about each lane's retrieval grain — does a
#: consumer want the row, or a window spanning it — and that belongs to whoever owns the
#: lane. The value is the namespace, so a fix that forgets to bump the version still fails.
#: Empty: every shipped segment lane now declares a policy.
_KNOWN_MISSING: dict[str, str] = {}


def _versions(artifact: Path) -> list[str]:
    return sorted(
        (p.name for p in artifact.iterdir() if p.is_dir() and p.name[0].isdigit()),
        key=lambda n: [int(x) for x in n.split(".")],
    )


class Case(NamedTuple):
    resource_id: str
    version: str
    namespace: str
    body: dict[str, Any]


def _segment_schema_cases() -> list[Case]:
    """The NEWEST version of every shipped segment-plane schema.

    Newest only, following G10's rule: a published version is immutable history and the
    rule binds what a new import would pick.
    """
    out = []
    if not _SCHEMAS.is_dir():
        return out
    for artifact in sorted(_SCHEMAS.iterdir()):
        if not artifact.is_dir():
            continue
        versions = _versions(artifact)
        if not versions:
            continue
        body_path = artifact / versions[-1] / "body.json"
        if not body_path.is_file():
            continue
        try:
            body = json.loads(body_path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if body.get("plane") != "segment":
            continue
        out.append(Case(artifact.name, versions[-1], str(body.get("namespace") or ""), body))
    return out


_CASES = _segment_schema_cases()


def declares_policy(body: dict[str, Any]) -> bool:
    """Whether the body declares a policy at all. `enabled: false` COUNTS.

    That distinction is the whole point of the error code: `enabled: false` states that
    the source grain IS the retrieval grain and that the question was considered, where
    omitting the block says nobody ever authored one.
    """
    return isinstance(body.get("granularityPolicy"), dict)


def test_there_are_segment_schemas_to_check() -> None:
    assert len(_CASES) >= 8, (
        f"only {len(_CASES)} segment-plane schemas were found; the walk or the `plane` "
        "key has probably changed"
    )


@pytest.mark.parametrize("case", _CASES, ids=[f"{c.resource_id}/{c.version}" for c in _CASES])
def test_every_segment_schema_declares_a_granularity_policy(case: Case) -> None:
    if declares_policy(case.body):
        return
    excused = _KNOWN_MISSING.get(case.resource_id)
    assert excused == case.namespace, (
        f"{case.resource_id}@{case.version} (namespace {case.namespace!r}) declares no "
        "granularityPolicy. A segment-plane major without one is refused SCHEMA-046 by "
        "the SECOND of the three calls an import makes — after the block has been created "
        "and has taken the namespace — so the failure presents as an orphaned block and a "
        "retry collides until it is deleted by hand. Declare one; `enabled: false, "
        "policyVersion: 1` is the shape for a lane whose source grain IS its retrieval "
        "grain (see chapter-segment-schema)."
    )


def test_the_ledger_describes_exactly_what_is_missing_today() -> None:
    """May shrink, never grow — and an entry that gets fixed must be removed, or the
    ledger stops describing the tree."""
    actual = {c.resource_id: c.namespace for c in _CASES if not declares_policy(c.body)}
    assert actual == _KNOWN_MISSING, (
        "the known-missing ledger no longer matches the tree.\n"
        f"  missing but not in the ledger: { {k: v for k, v in actual.items() if _KNOWN_MISSING.get(k) != v} }\n"
        f"  in the ledger but now fixed:   { {k: v for k, v in _KNOWN_MISSING.items() if actual.get(k) != v} }"
    )


def test_the_debt_is_counted() -> None:
    # 4 when this guard was written. The number only ever goes down.
    assert len(_KNOWN_MISSING) == 0


class TestItReproducesTheLiveFailure:
    """`scene-segment-schema` shipped once without a policy and failed a live import; the
    shipped body is the repair, and the same body without its policy is the failure."""

    def _body(self) -> dict[str, Any]:
        return json.loads(
            (_SCHEMAS / "scene-segment-schema" / "1.0.0" / "body.json").read_text(encoding="utf-8")
        )

    def test_the_shape_that_failed_the_import_is_flagged(self) -> None:
        unfixed = {k: v for k, v in self._body().items() if k != "granularityPolicy"}
        assert unfixed["namespace"] == "structure.scenes"
        assert not declares_policy(unfixed)

    def test_the_repair_is_clean(self) -> None:
        body = self._body()
        assert declares_policy(body)
        assert body["granularityPolicy"] == {"enabled": False, "policyVersion": 1}

    def test_a_disabled_policy_counts_as_declared(self) -> None:
        """The precedents all declare `enabled: false`; refusing that would flag the
        very resources that fixed this."""
        assert declares_policy({"granularityPolicy": {"enabled": False, "policyVersion": 1}})
        assert not declares_policy({})
        assert not declares_policy({"granularityPolicy": None})
