"""Tests for the conformed cross-domain invocation view.

The view has no writer, so the failure modes are all in its SQL. The one worth the most
attention is column ORDER: a UNION ALL matches by position, not by name, so two branches
listing the same columns differently swap values between them with no error at all — a
status landing in ``scope_id`` reads as a corrupt export rather than a bad view.
"""

from __future__ import annotations

import pytest
from shared_utilities.invocation_conformed_view import (
    CONFORMED_COLUMNS,
    ConformedSource,
    build_conformed_query_sql,
    executions_source,
    invocations_source,
)

CATALOG = "s3tablescatalog/mlake-dev-cold"


def _models():
    return invocations_source(
        catalog=CATALOG,
        database="mlake_dev_models_invocations",
        table="invocations",
        domain="models",
    )


def _agents():
    return invocations_source(
        catalog=CATALOG,
        database="mlake_dev_agents_invocations",
        table="invocations",
        domain="agents",
    )


def _playback():
    return executions_source(
        catalog=CATALOG,
        database="mlake_dev_pipelines_exec",
        table="executions",
        domain="playback",
        step_rows=False,
    )


def _nodes():
    return executions_source(
        catalog=CATALOG,
        database="mlake_dev_pipelines_exec",
        table="executions",
        domain="nodes",
        step_rows=True,
    )


class TestTheUnionShape:
    def test_every_branch_projects_the_columns_in_the_same_order(self) -> None:
        """The property that matters most.

        Athena aligns UNION ALL branches by POSITION. Two branches with matching arity
        but different order produce a view that silently mixes fields.
        """
        sql = build_conformed_query_sql([_models(), _agents(), _playback(), _nodes()])
        branches = sql.split("UNION ALL")
        assert len(branches) == 4
        orders = []
        for branch in branches:
            order = [
                line.strip().rstrip(",").split(" AS ")[-1]
                for line in branch.splitlines()
                if " AS " in line
            ]
            orders.append(order)
        assert all(order == list(CONFORMED_COLUMNS) for order in orders), orders

    def test_a_source_missing_a_column_is_refused(self) -> None:
        """Refused at construction rather than producing a shifted view."""
        incomplete = {column: column for column in CONFORMED_COLUMNS[:-1]}
        with pytest.raises(ValueError, match="missing conformed columns"):
            ConformedSource(qualified_table='"c"."d"."t"', expressions=incomplete)

    def test_a_source_with_an_unknown_column_is_refused(self) -> None:
        """The union's shape is fixed; an extra column means the source and the view
        disagree about what is being selected."""
        extra = {column: column for column in CONFORMED_COLUMNS}
        extra["something_else"] = "1"
        with pytest.raises(ValueError, match="unknown columns"):
            ConformedSource(qualified_table='"c"."d"."t"', expressions=extra)

    def test_an_empty_query_is_refused(self) -> None:
        # It would return zero rows and read as "nothing ran".
        with pytest.raises(ValueError, match="not a query"):
            build_conformed_query_sql([])

    def test_it_emits_a_bare_select(self) -> None:
        """Not a CREATE VIEW. Athena refuses a view whose definition references the
        federated S3 Tables catalog, whatever database it is targeted at - measured, with
        the same wall cost_analytics.py hit for cost facts."""
        sql = build_conformed_query_sql([_models()])
        assert sql.lstrip().startswith("SELECT")
        assert "CREATE" not in sql.upper()

    def test_it_unions_all_rather_than_union(self) -> None:
        """Plain UNION deduplicates on the whole row, silently merging two genuinely
        distinct invocations that happen to agree on every projected column."""
        sql = build_conformed_query_sql([_models(), _agents()])
        assert "UNION ALL" in sql
        assert "UNION\n" not in sql.replace("UNION ALL", "")


class TestTheNativeExports:
    def test_the_domain_is_a_literal_not_the_stored_column(self) -> None:
        """Each branch reads ONE domain's table, so the domain is a property of where the
        row came from. Trusting the column would let a projector bug relabel rows across
        the whole view."""
        assert _models().expressions["domain"] == "'models'"
        assert _agents().expressions["domain"] == "'agents'"

    def test_the_columns_pass_straight_through(self) -> None:
        """These tables are already written from the conformed contract, so any
        transformation here would be a second interpretation of it."""
        models = _models().expressions
        for column in ("status", "started_at", "usage", "cost", "scope_id"):
            assert models[column] == column

    def test_the_native_branches_need_no_predicate(self) -> None:
        assert _models().where == ""


class TestPlaybackAndNodes:
    def test_they_split_on_row_key_not_step_name(self) -> None:
        """A record with an explicit step_name of None once made a parent row look like
        a step row; the pipelines module documents that bug and settled on row_key."""
        assert _playback().where == "row_key = 'EXEC#'"
        assert _nodes().where == "row_key <> 'EXEC#'"
        assert "step_name" not in _playback().where

    def test_they_read_the_same_table(self) -> None:
        """One export feeds two conformed domains; neither needs a writer of its own."""
        assert _playback().qualified_table == _nodes().qualified_table

    def test_a_node_invocation_id_is_unique_across_steps(self) -> None:
        """The execution id alone repeats for every step, and the conformed natural key
        is (tenant, domain, invocation_id) — two steps sharing an id would collapse into
        one row in any grouped query."""
        assert _nodes().expressions["invocation_id"] == "execution_id || '#' || row_key"

    def test_a_playback_invocation_is_the_execution(self) -> None:
        assert _playback().expressions["invocation_id"] == "execution_id"

    def test_the_node_scope_is_the_step(self) -> None:
        """The node is what ran; the pipeline is attribution, not identity."""
        assert _nodes().expressions["scope_id"] == "step_name"

    def test_the_playback_scope_is_the_pipeline(self) -> None:
        assert _playback().expressions["scope_id"] == "pipeline_id"

    def test_the_partition_column_is_derived(self) -> None:
        """This table has no partition column of its own, and substr of a millisecond
        ISO-8601 timestamp is a date prefix whose lexicographic order is chronological."""
        assert _playback().expressions["started_date"] == "substr(start_time, 1, 10)"


class TestStatusNormalisation:
    @pytest.mark.parametrize(
        ("native", "conformed"),
        [
            ("SUCCEEDED", "SUCCEEDED"),
            ("COMPLETED", "SUCCEEDED"),
            ("FAILED", "FAILED"),
            ("TIMED_OUT", "FAILED"),
            ("ABORTED", "CANCELLED"),
            ("RUNNING", "IN_PROGRESS"),
        ],
    )
    def test_step_functions_statuses_map_onto_the_conformed_set(
        self, native: str, conformed: str
    ) -> None:
        """TIMED_OUT and ABORTED collapse rather than becoming conformed statuses only
        one surface emits, which every cross-domain reader would have to learn."""
        status = _playback().expressions["status"]
        assert f"WHEN '{native}' THEN '{conformed}'" in status

    def test_an_unknown_status_becomes_in_progress_not_passed_through(self) -> None:
        """Passing it through would put a value in the status column that no reader's
        filter matches, so the row would be invisible to every status query while still
        counting in totals. "We do not know that this finished" is the honest reading."""
        assert "ELSE 'IN_PROGRESS' END" in _playback().expressions["status"]

    def test_the_comparison_is_case_insensitive(self) -> None:
        assert _playback().expressions["status"].startswith("CASE upper(")

    def test_the_original_status_survives_a_failure(self) -> None:
        """So collapsing TIMED_OUT into FAILED loses nothing."""
        error_code = _playback().expressions["error_code"]
        assert "TIMED_OUT" in error_code
        assert "upper(status)" in error_code


class TestAbsentIsNotEmpty:
    def test_executions_report_no_usage_rather_than_empty_usage(self) -> None:
        """'{}' would read as "measured nothing", which is a different claim from "does
        not measure". Pipeline cost is published by the domains the steps invoke."""
        assert _playback().expressions["usage"] == "CAST(NULL AS varchar)"
        assert _playback().expressions["cost"] == "CAST(NULL AS varchar)"

    def test_a_missing_correlation_id_is_empty_not_null(self) -> None:
        """The native exports guarantee a string here, so the column's meaning should
        not change depending on which branch a row came from."""
        assert _playback().expressions["correlation_id"] == "''"


class TestTheRenderedSql:
    def test_tables_are_fully_qualified(self) -> None:
        """A view resolved against whatever database the session happens to be in is a
        view that reads different data depending on who queries it."""
        sql = build_conformed_query_sql([_models()])
        assert f'"{CATALOG}"."mlake_dev_models_invocations"."invocations"' in sql

    def test_a_predicate_is_emitted_only_where_one_exists(self) -> None:
        assert "WHERE" not in build_conformed_query_sql([_models()])
        assert "WHERE row_key = 'EXEC#'" in build_conformed_query_sql([_playback()])

    def test_all_four_surfaces_union_into_one_view(self) -> None:
        sql = build_conformed_query_sql([_models(), _agents(), _playback(), _nodes()])
        for domain in ("'models'", "'agents'", "'playback'", "'nodes'"):
            assert domain in sql


class TestItIsSafeToSAVE:
    """This text is published as a SAVED query, so it is run by people who did not write
    it. Anything resolved relatively would read different data depending on the session."""

    def test_every_source_is_fully_qualified(self) -> None:
        sql = build_conformed_query_sql([_models(), _agents(), _playback(), _nodes()])
        # Three-part names DO work in a FROM clause - measured. It was the CREATE VIEW
        # wrapper that Athena refused, not this.
        assert sql.count(f'"{CATALOG}"') == 4

    def test_it_names_no_target_database(self) -> None:
        """Where the query is SAVED is a CloudFormation property, not part of the text.
        Embedding it would tie one canonical definition to one location."""
        sql = build_conformed_query_sql([_models()])
        assert "conformed" not in sql.lower()
