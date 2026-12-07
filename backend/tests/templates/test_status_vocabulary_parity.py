"""The job/resource status vocabulary is a cross-boundary contract — guard it.

``domain/import_state.py`` owns the vocabulary; the frontend's
``features/templates/config/statusTiers.ts`` maps every member to a status tier.
A member renamed or added on one side does **not** fail a type check on either:
the frontend's tier lookups fall back to ``neutral``, so a danger state renders
calm and a new state renders as if nothing were happening. That is the failure this
file exists to catch, and it is the same class of drift the closed facet-axis
enum exists to prevent — a name that must be byte-identical across four places has
to be asserted somewhere.

The test parses the TypeScript source rather than importing it, which is enough:
the object literals are the declaration, and their keys are the contract.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from templates.domain.import_state import CreateStatus, JobState, RollbackStatus

_TIERS_TS = (
    Path(__file__).resolve().parents[3]
    / "frontend"
    / "src"
    / "features"
    / "templates"
    / "config"
    / "statusTiers.ts"
)


def _object_keys(source: str, const_name: str) -> set[str]:
    """Extract the keys of ``export const <name> = { ... }`` from TS source."""
    match = re.search(
        rf"export const {re.escape(const_name)} = \{{(.*?)\n\}} as const",
        source,
        re.DOTALL,
    )
    if match is None:  # pragma: no cover — surfaced as a test failure below
        raise AssertionError(f"{const_name} not found in {_TIERS_TS.name}")
    return set(re.findall(r"^\s*([a-z_][a-z0-9_]*):", match.group(1), re.MULTILINE))


@pytest.fixture(scope="module")
def tiers_source() -> str:
    if not _TIERS_TS.exists():  # pragma: no cover
        pytest.skip(f"{_TIERS_TS} not present")
    return _TIERS_TS.read_text(encoding="utf-8")


def test_the_frontend_tiers_every_job_state_the_backend_can_write(tiers_source):
    assert _object_keys(tiers_source, "JOB_STATE_TIERS") == {s.value for s in JobState}


def test_the_frontend_tiers_every_create_status(tiers_source):
    assert _object_keys(tiers_source, "RESOURCE_CREATE_STATUS_TIERS") == {
        s.value for s in CreateStatus
    }


def test_the_frontend_tiers_every_rollback_status(tiers_source):
    # Including `none`: the "no rollback yet" case is rendered on every row of
    # every job that has not been rolled back, which is most of them.
    assert _object_keys(tiers_source, "RESOURCE_ROLLBACK_STATUS_TIERS") == {
        s.value for s in RollbackStatus
    }


def test_the_extractor_would_notice_a_missing_member(tiers_source):
    # A parity test whose parser silently returns an empty set passes forever.
    assert len(_object_keys(tiers_source, "JOB_STATE_TIERS")) == 11


def test_the_frontend_tiers_every_update_status(tiers_source):
    """The third axis is a cross-boundary contract like the other two.

    `update_status` is written only by the update machine (the design keeps
    `create_status` frozen), so an unmapped member here renders `neutral` — a
    `refused` update would read as calm on the one surface that reports it.
    """
    from templates.domain.import_state import UpdateStatus

    assert _object_keys(tiers_source, "RESOURCE_UPDATE_STATUS_TIERS") == {
        s.value for s in UpdateStatus
    }


# ---------------------------------------------------------------------------
# The counts block — the same contract, one transformation further on
# ---------------------------------------------------------------------------
#
# ``resource_counts`` keys its dict by the ResourceStatus **values**, and the
# response envelope then camelCases every key on the way out
# (``to_camel_case_dict``, recursive). So the frontend's ``JobCounts`` must
# declare the CAMELCASED spellings, while ``statusTiers`` — which keys by status
# *values*, never transformed — keeps the snake_case ones. That asymmetry is
# easy to get wrong in exactly one direction, and its failure mode is silent:
# ``counts.created_inactive`` reads ``undefined``, which is falsy, so the
# surface that depends on it renders as though the count were zero. It went
# unnoticed because the only counts any surface rendered — ``created``,
# ``failed``, ``total`` — are single words and identical in both spellings.

_TYPES_TS = (
    Path(__file__).resolve().parents[3] / "frontend" / "src" / "features" / "templates" / "types.ts"
)


def _interface_keys(source: str, name: str) -> set[str]:
    """Extract the property names of ``export interface <name> { ... }``."""
    match = re.search(
        rf"export interface {re.escape(name)} \{{(.*?)\n\}}",
        source,
        re.DOTALL,
    )
    if match is None:  # pragma: no cover — surfaced as a test failure below
        raise AssertionError(f"interface {name} not found in {_TYPES_TS.name}")
    return set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\??:", match.group(1), re.MULTILINE))


@pytest.fixture(scope="module")
def types_source() -> str:
    if not _TYPES_TS.exists():  # pragma: no cover
        pytest.skip(f"{_TYPES_TS} not present")
    return _TYPES_TS.read_text(encoding="utf-8")


def test_job_counts_declares_exactly_the_camelcased_wire_keys(types_source):
    from shared_utilities.api_helpers import to_camel_case_dict
    from templates.domain.import_state import UpdateStatus, resource_counts

    # One row per status, so every key the backend can emit is present. All three axes,
    # because `resource_counts` keys by the whole ResourceStatus vocabulary and a member
    # reachable only through the update axis is just as silent when it is missing.
    states: dict[str, dict[str, str]] = {
        f"c{i}": {"create_status": status.value, "rollback_status": RollbackStatus.NONE.value}
        for i, status in enumerate(CreateStatus)
    }
    states.update(
        {
            f"u{i}": {"create_status": CreateStatus.CREATED.value, "update_status": status.value}
            for i, status in enumerate(UpdateStatus)
        }
    )
    wire = to_camel_case_dict(resource_counts(states))

    assert _interface_keys(types_source, "JobCounts") == set(wire), (
        "JobCounts must match the CAMELCASED wire keys — a snake_case property "
        "here reads undefined at runtime, which is falsy and therefore silent"
    )


def test_the_interface_extractor_would_notice_an_empty_parse(types_source):
    assert len(_interface_keys(types_source, "JobCounts")) == 22


def test_rollback_statuses_also_reach_the_counts_block(types_source):
    """A rollback outcome is a presentation status too (`deleted`, `refused`,
    `retained_modified_since_import`, `superseded`), so the same interface has to
    cover both axes — not just the create axis."""
    from shared_utilities.api_helpers import to_camel_case_dict
    from templates.domain.import_state import resource_counts

    states = {
        f"r{i}": {"create_status": CreateStatus.CREATED.value, "rollback_status": status.value}
        for i, status in enumerate(RollbackStatus)
    }
    wire = to_camel_case_dict(resource_counts(states))
    assert set(wire) <= _interface_keys(types_source, "JobCounts")
