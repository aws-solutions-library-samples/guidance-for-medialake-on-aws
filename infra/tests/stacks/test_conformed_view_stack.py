"""Synth-time tests for the cross-domain conformed view stack.

The SQL itself is tested in the layer. What matters here is placement and coupling: a
cross-domain view must not sit inside any one domain's boundary, and it must not take
CloudFormation exports on the stacks it reads.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.conformed_view_stack import ConformedViewStack, ConformedViewStackProps

PREFIX = "mlake"
ENVIRONMENT = "dev"


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    stack = ConformedViewStack(
        app,
        f"Conformed-{ENVIRONMENT}",
        props=ConformedViewStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


def _view_props(template: Template) -> dict:
    """The named query's properties.

    A named query, not a view: Athena refuses a view whose definition references the
    federated S3 Tables catalog - measured, and the same wall cost_analytics.py hit.
    """
    resources = template.find_resources("AWS::Athena::NamedQuery")
    assert len(resources) == 1
    return next(iter(resources.values()))["Properties"]


class TestItOwnsItsOwnBoundary:
    def test_it_has_its_own_glue_database(self, template: Template) -> None:
        """Not a domain's namespace. A namespace is that domain's ownership boundary, so
        a view over three other domains inside it makes that domain's permissions the de
        facto gate on everyone's data."""
        databases = template.find_resources("AWS::Glue::Database")
        assert len(databases) == 1
        name = next(iter(databases.values()))["Properties"]["DatabaseInput"]["Name"]
        assert name == f"{PREFIX}_{ENVIRONMENT}_conformed"

    def test_it_has_its_own_workgroup(self, template: Template) -> None:
        """So another team's queries do not show up in a domain's Athena spend."""
        workgroups = template.find_resources("AWS::Athena::WorkGroup")
        assert len(workgroups) == 1
        props = next(iter(workgroups.values()))["Properties"]
        assert props["Name"] == f"{PREFIX}-{ENVIRONMENT}-conformed-cold"
        assert props["WorkGroupConfiguration"]["EnforceWorkGroupConfiguration"] is True

    def test_its_results_go_to_its_prefix_of_the_reports_bucket(self, template: Template) -> None:
        """It used to write to a ``aws-athena-query-results-*`` bucket no stack creates."""
        props = next(iter(template.find_resources("AWS::Athena::WorkGroup").values()))["Properties"]
        location = props["WorkGroupConfiguration"]["ResultConfiguration"]["OutputLocation"]
        assert (
            location
            == f"s3://{PREFIX}-{ENVIRONMENT}-reports-1234567-us-east-1/athena-cold/conformed/"
        )

    def test_it_creates_no_custom_resource(self, template: Template) -> None:
        """A named query is native CloudFormation, so this stack needs no provisioner and
        takes no dependency on the cold tier's custom resource being healthy."""
        assert template.find_resources("Custom::ColdTierConformedView") == {}

    def test_it_creates_no_iceberg_table(self, template: Template) -> None:
        """A view is a stored query with no storage. Creating a table here would make
        this a second writer of records that already exist."""
        assert template.find_resources("Custom::ColdTierIcebergTable") == {}
        assert template.find_resources("AWS::S3Tables::Table") == {}
        assert template.find_resources("AWS::S3Tables::Namespace") == {}

    def test_the_view_is_created_in_its_own_database(self, template: Template) -> None:
        props = _view_props(template)
        assert props["Database"] == f"{PREFIX}_{ENVIRONMENT}_conformed"


class TestItTakesNoCrossStackExports:
    def test_it_imports_nothing(self, template: Template) -> None:
        """An export would couple this stack to three others such that none could change
        a table without a cross-stack update, and CloudFormation refuses to delete an
        exported value still consumed — which is how a stack becomes impossible to roll
        back."""
        body = json.dumps(template.to_json())
        assert "Fn::ImportValue" not in body

    def test_the_source_names_are_computed(self, template: Template) -> None:
        """Deterministic naming gives the same guarantee as an export with no coupling:
        if the names disagree the view fails to create, loudly."""
        sql = _view_props(template)["QueryString"]
        assert f"{PREFIX}_{ENVIRONMENT}_models_invocations" in sql
        assert f"{PREFIX}_{ENVIRONMENT}_agents_invocations" in sql
        assert f"{PREFIX}_{ENVIRONMENT}_pipelines_exec" in sql


class TestTheRenderedView:
    def test_all_four_surfaces_are_present(self, template: Template) -> None:
        sql = _view_props(template)["QueryString"]
        for domain in ("'models'", "'agents'", "'playback'", "'nodes'"):
            assert domain in sql, domain

    def test_playback_and_nodes_read_one_export(self, template: Template) -> None:
        """Split on row_key. Neither needs a writer of its own, and a second export
        would give one execution two rows that can disagree about its status."""
        sql = _view_props(template)["QueryString"]
        assert "WHERE row_key = 'EXEC#'" in sql
        assert "WHERE row_key <> 'EXEC#'" in sql

    def test_the_sql_is_rendered_at_synth_time(self, template: Template) -> None:
        """So the definition is reviewable and diffable in the template, and a change to
        it is a visible change set."""
        sql = _view_props(template)["QueryString"]
        assert isinstance(sql, str)
        # A bare SELECT. Athena refuses CREATE VIEW over the federated catalog.
        assert sql.lstrip().startswith("SELECT")

    def test_the_sources_are_fully_qualified_to_the_table_bucket_catalog(
        self, template: Template
    ) -> None:
        """S3 Tables is queried as s3tablescatalog/{bucket}; the bare catalog resolves to
        no bucket and every query fails with a confusing "database not found"."""
        assert (
            f'"s3tablescatalog/{PREFIX}-{ENVIRONMENT}-cold"' in _view_props(template)["QueryString"]
        )

    def test_the_query_depends_on_its_database_and_workgroup(self, template: Template) -> None:
        """work_group is passed the workgroup's NAME - a literal string, not a token - so
        CloudFormation sees no reference and is free to create the query first. That fails
        with "WorkGroup is not found", and only SOMETIMES, which is the worst kind of
        ordering bug to ship."""
        resource = next(iter(template.find_resources("AWS::Athena::NamedQuery").values()))
        depends = json.dumps(resource.get("DependsOn", []))
        assert "ConformedDatabase" in depends
        assert "ConformedWorkGroup" in depends


class TestItCanBeNarrowed:
    def test_executions_can_be_excluded(self) -> None:
        """An environment without the pipelines export should not get a view that
        references a table it does not have."""
        app = App()
        stack = ConformedViewStack(
            app,
            "Narrow",
            props=ConformedViewStackProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                include_executions=False,
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        sql = _view_props(Template.from_stack(stack))["QueryString"]
        assert "'playback'" not in sql
        assert "'models'" in sql
