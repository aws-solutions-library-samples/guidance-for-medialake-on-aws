"""CDK assertion tests for PipelineHydrationStack.

Verifies:
- Two CloudFormation Custom Resources exist (seeder + instantiation).
- The hydration Lambda carries PLATFORM_API_BASE_URL — it reaches the Templates
  Service through the shared gateway, not by invoking Lambdas directly.
- The IAM grant is execute-api:Invoke (the signed seam),
  not lambda:InvokeFunction on the templates-api / pipelines-api ARNs.
- The hydration CR receives every hydrated entry with its tenant (EntriesJson):
  the pipeline registry AND the starter packs.
- Synth-time bundling generates the hydration manifest + a body per template.
- No Fn::ImportValue cross-stack references (SSM-only pattern).

"""

import json
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from constants import TemplatesService
from stacks.pipeline_hydration_stack import (
    PipelineHydrationStack,
    PipelineHydrationStackProps,
)
from template_sources import resource_dir, unmaintained_templates

_REPO_ROOT = Path(__file__).resolve().parents[3]
_SEED_HANDLER_DIR = (
    Path(__file__).resolve().parents[2] / "custom_resources" / "seed_platform_templates"
)


@pytest.fixture(scope="module")
def template() -> Template:
    """Synth the stack once for the whole module.

    Every test used to build its own App and stack, so the same stack synthed
    eight times — and each synth rewrites the shared, gitignored bundle directory
    under ``custom_resources/seed_platform_templates`` (see
    PlatformTemplateSeeder). Synthing once per module keeps the assertions
    identical while doing a fraction of the work; the seeder itself is what makes
    concurrent bundling safe.
    """
    stack = PipelineHydrationStack(
        App(),
        "PipelineHydration-dev",
        props=PipelineHydrationStackProps(
            environment="dev",
            resource_prefix="mlake",
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def env() -> Environment:
    return Environment(account="123456789012", region="us-east-1")


def _template(app: App, env: Environment) -> Template:
    """Synth a FRESH stack, for the tests that cannot reuse the module fixture.

    Most assertions only read a synthed template and should take the module-scoped
    ``template`` above. These three need their own synth: two assert on what the
    synth *writes* (the gitignored bundle directory), and one patches the hydration
    constants and asserts the synth itself RAISES — which a cached template, synthed
    before the patch, cannot observe.
    """
    stack = PipelineHydrationStack(
        app,
        "PipelineHydration-dev",
        props=PipelineHydrationStackProps(
            environment="dev",
            resource_prefix="mlake",
        ),
        env=env,
    )
    return Template.from_stack(stack)


class TestCustomResources:
    def test_two_custom_resources_exist(self, template):
        """Stack must contain exactly the seeder CR and the instantiation CR."""
        # Provider framework wraps each CR in an AWS::CloudFormation::CustomResource
        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        # There may be provider-framework internal custom resources too (log retention,
        # waiter state machine) — we assert at least 2 are present.
        assert len(resources) >= 2, (
            f"Expected at least 2 CustomResources (seeder + instantiation), found {len(resources)}"
        )

    def test_hydration_cr_lists_every_entry_with_its_tenant(self, app, env):
        """EntriesJson covers the pipeline registry AND the starter packs, each
        entry stamped with the target tenant (a parameter, never a constant)."""
        template = _template(app, env)
        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        entries_json_values = [
            res["Properties"]["EntriesJson"]
            for res in resources.values()
            if "EntriesJson" in res.get("Properties", {})
        ]
        assert len(entries_json_values) == 1, "Expected exactly one hydration CR"
        entries = json.loads(entries_json_values[0])

        pipelines = {
            (e["entry_id"], e["version"]) for e in entries if e["plane"] == "internal_template"
        }
        assert pipelines == set(TemplatesService.HYDRATED_PIPELINE_TEMPLATES)
        packs = {(e["entry_id"], e["version"]) for e in entries if e["plane"] == "package"}
        assert packs == set(TemplatesService.HYDRATED_STARTER_PACKS)

        for entry in entries:
            assert entry["tenant_id"] == "default"
        pipeline_names = [
            e["variables"]["pipeline_name"] for e in entries if e["plane"] == "internal_template"
        ]
        assert all(" " not in name for name in pipeline_names), (
            "Pipeline names must satisfy PIPE_004 (no spaces)"
        )

    def test_seeder_cr_carries_bundle_change_detection(self, template):
        """The seeder CR re-runs when the hydrated set or bundle content changes."""
        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        seeder = [
            res["Properties"]
            for res in resources.values()
            if "HydratedTemplates" in res.get("Properties", {})
        ]
        assert len(seeder) == 1, "Expected exactly one seeder CR"
        expected_ids = [f"{tid}@{ver}" for tid, ver in TemplatesService.HYDRATED_PIPELINE_TEMPLATES]
        assert seeder[0]["HydratedTemplates"] == expected_ids
        assert seeder[0]["BundleHash"]


class TestSynthTimeBundle:
    def test_hydration_manifest_and_bodies_generated(self, template):
        """Synth generates hydration-manifest.json + one body per template."""
        assert template  # the module fixture's synth is what wrote the bundle

        manifest_path = _SEED_HANDLER_DIR / "hydration-manifest.json"
        assert manifest_path.is_file(), "hydration-manifest.json must be generated"
        entries = json.loads(manifest_path.read_text())["templates"]
        ids = {(e["template_id"], e["version"]) for e in entries}
        assert ids == set(TemplatesService.HYDRATED_PIPELINE_TEMPLATES)

        for entry in entries:
            body = (
                _SEED_HANDLER_DIR
                / "templates"
                / entry["template_id"]
                / entry["version"]
                / "body.json"
            )
            assert body.is_file(), f"Bundled body missing for {entry['template_id']}"
            graph = json.loads(body.read_text())
            assert graph["nodes"] and graph["edges"], "Body must carry a real graph"
            # Metadata parsed from the canonical manifest.yaml.
            assert entry["name"]
            assert entry["description"]
            assert entry["category"]

    def test_catalog_bundle_covers_every_shipped_manifest(self, app, env):
        """The seeder bundle carries the WHOLE shipped library.

        Every ``manifest.yaml`` under ``extensions/templates/`` must appear in
        ``catalog-manifest.json`` (converted to JSON, body copied verbatim for
        resources) — the seeding pass publishes exactly this index, so an entry
        missing here is an entry silently absent from every fresh environment.
        The one exception is ``extensions/templates/unmaintained.yaml``: those
        entries are held back on purpose, and every version of them is.
        """
        _template(app, env)  # synth triggers the bundling

        catalog_index = _SEED_HANDLER_DIR / "catalog-manifest.json"
        assert catalog_index.is_file(), "catalog-manifest.json must be generated"
        entries = json.loads(catalog_index.read_text())["entries"]

        templates_root = Path(__file__).resolve().parents[3] / "extensions" / "templates"
        unmaintained = unmaintained_templates(templates_root.parents[1])
        shipped = {
            (p.parent.parent.name, p.parent.name)
            for p in templates_root.rglob("manifest.yaml")
            if not unmaintained.excludes(
                "package" if p.parents[2].name == "packages" else "resource",
                p.parent.parent.name,
            )
        }
        bundled = {(e["id"], e["version"]) for e in entries}
        assert bundled == shipped, "catalog bundle drifted from extensions/templates"

        for entry in entries:
            assert (_SEED_HANDLER_DIR / "catalog" / entry["manifest_path"]).is_file()
            if entry["kind"] == "resource":
                assert (_SEED_HANDLER_DIR / "catalog" / entry["body_path"]).is_file()

    def test_unmaintained_templates_are_never_bundled(self, app, env):
        """Kept in the repository, absent from every deployment's catalog: no version
        of a registered package or resource, and none of their READMEs, is bundled."""
        _template(app, env)
        # The registry is empty today: the unmaintained templates were removed rather than
        # held back. The file must still be present and well-formed, so an entry added later
        # is enforced by the checks below instead of being read as an absent registry.
        assert (_REPO_ROOT / "extensions" / "templates" / "unmaintained.yaml").is_file()
        unmaintained = unmaintained_templates(_REPO_ROOT)
        entries = json.loads((_SEED_HANDLER_DIR / "catalog-manifest.json").read_text())["entries"]
        leaked = sorted(
            f"{e['kind']}:{e['id']}@{e['version']}"
            for e in entries
            if unmaintained.excludes(e["kind"], e["id"])
        )
        assert not leaked, f"unmaintained templates reached the catalog bundle: {leaked}"
        for plane, ids in (
            ("packages", unmaintained.packages),
            ("resources", unmaintained.resources),
        ):
            for entry_id in ids:
                assert not (_SEED_HANDLER_DIR / "catalog" / plane / entry_id).exists(), entry_id
        # Still in the repository: held back from publication, not deleted.
        for entry_id in unmaintained.packages:
            assert (_REPO_ROOT / "extensions" / "templates" / "packages" / entry_id).is_dir()
        for entry_id in unmaintained.resources:
            assert list(
                (_REPO_ROOT / "extensions" / "templates" / "resources").glob(f"*/{entry_id}")
            )

    def test_hydrated_set_is_derived_and_every_entry_is_marked_fit(self, app, env):
        """Every hydrated pipeline comes from a manifest that declares both markers.

        Selection (``hydration.platform``) and fitness (``hydration.auto``) are read
        from the manifest; there is no CDK pin to disagree with it, and the
        derivation refuses ``platform`` without ``auto`` (see
        ``tests/test_hydration_derivation.py``). Here we check the shipped tree.
        """
        import yaml

        for template_id, version in TemplatesService.HYDRATED_PIPELINE_TEMPLATES:
            manifest = yaml.safe_load(
                resource_dir(_REPO_ROOT, template_id, version).joinpath("manifest.yaml").read_text()
            )
            hyd = manifest["spec"]["hydration"]
            assert hyd.get("auto") is True and hyd.get("platform") is True, (template_id, version)


class TestInstantiationLambda:
    def test_platform_api_url_env_var_present(self, app, env):
        """The hydration Lambda talks to the shared gateway, nothing else."""
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like({"PLATFORM_API_BASE_URL": Match.any_value()})
                }
            },
        )


class TestIAMGrants:
    """The signed seam replaced the direct-invoke path."""

    def test_execute_api_invoke_grant_present(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "PipelineHydrationInvokeSharedApi",
                                    "Action": "execute-api:Invoke",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_no_lambda_invoke_grant_on_any_api_lambda(self, app, env):
        """The fabricated-claims path is gone; a direct invoke bypasses the
        platform authorizer, so this stack must hold NO lambda:InvokeFunction on
        the templates-api or pipelines-api functions."""
        template = _template(app, env)
        policies = template.find_resources("AWS::IAM::Policy")
        for policy in policies.values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = statement.get("Action", [])
                actions = [actions] if isinstance(actions, str) else actions
                if "lambda:InvokeFunction" not in actions:
                    continue
                resources = statement.get("Resource", [])
                resources = [resources] if isinstance(resources, str) else resources
                for resource in resources:
                    text = json.dumps(resource)
                    assert "templates-api" not in text, statement
                    assert "pipelines-api" not in text, statement


class TestSSMOnly:
    def test_no_cfn_imports(self, template):
        """No Fn::ImportValue — all cross-stack references must use SSM."""
        _assert_no_import_value(template.to_json())


def _assert_no_import_value(obj, path=""):
    if isinstance(obj, dict):
        assert "Fn::ImportValue" not in obj, f"Found Fn::ImportValue at {path} — use SSM"
        for key, value in obj.items():
            _assert_no_import_value(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_import_value(item, f"{path}[{i}]")


# ---------------------------------------------------------------------------
# Entity-view seeds, the failure alarm, and the sweep
# ---------------------------------------------------------------------------

_HYDRATION_HANDLER_DIR = (
    Path(__file__).resolve().parents[2] / "custom_resources" / "instantiate_default_pipelines"
)


def _hydration_entries(template: Template) -> list[dict]:
    resources = template.find_resources("AWS::CloudFormation::CustomResource")
    values = [
        res["Properties"]["EntriesJson"]
        for res in resources.values()
        if "EntriesJson" in res.get("Properties", {})
    ]
    assert len(values) == 1, "Expected exactly one hydration CR"
    return json.loads(values[0])


class TestEntityViewSeedsAreHydrated:
    def test_the_entity_view_seeds_ride_the_resource_plane(self, app, env):
        """Not ``internal_template``: the pipelines are internal templates because
        they are instantiated per tenant from the internal library. A view definition
        is a shipped standalone resource, imported as authored."""
        entries = _hydration_entries(_template(app, env))
        resources = {(e["entry_id"], e["version"]) for e in entries if e["plane"] == "resource"}
        # The resource plane carries the entity views AND the shipped prompts a
        # hydrated pipeline binds by slug; nothing else rides it.
        assert resources == {
            *TemplatesService.HYDRATED_ENTITY_VIEWS,
            *TemplatesService.HYDRATED_PROMPTS,
        }
        assert resources  # a set comparison over two empty sets passes forever

    def test_only_the_seeded_types_are_pinned(self, app, env):
        """``POST /entity-views`` refuses a definition whose ``entityTypeId`` is not
        in the entities type-catalog projection (ENTITYVIEW-002), and the projection's
        SYSTEM rows come from the Schema service's system type seeder — which seeds
        exactly ``person``, ``location``, ``narrative-location``, ``character`` and
        ``production-location``.
        Pinning a view for an importable-only type (organization / topic / story) would
        fail the deploy on every account that has not imported that type."""
        # Asserted on the ENTRY IDS, which is what this row is about. Pinning the
        # versions here too made a routine release-bump look like a policy change:
        # a person-entity-view release bump was the only thing that failed this row.
        # The version pin has its own row below.
        assert {entry_id for entry_id, _version in TemplatesService.HYDRATED_ENTITY_VIEWS} == {
            "person-entity-view",
            "location-entity-view",
            "narrative-location-entity-view",
            "character-entity-view",
            "production-location-entity-view",
        }

    def test_the_pinned_versions_are_the_ones_the_catalog_ships(self, app, env):
        """A pinned version that the bundled catalog does not contain hydrates
        nothing: the seeder publishes from the catalog index, and the instantiation
        CR asks for whatever this constant names. They are two halves of one
        decision, so they are compared rather than each being trusted.

        Synthesizes first: `catalog-manifest.json` is GENERATED at synth time and
        gitignored, so reading it cold depends on a sibling test having run in this
        process. Under `-n auto` that is a coin toss — the test failed whenever it
        landed on a worker first (seen locally and on a fresh checkout)."""
        _template(app, env)
        index = json.loads((_SEED_HANDLER_DIR / "catalog-manifest.json").read_text())
        shipped = {(e["id"], e["version"]) for e in index["entries"]}
        for entry_id, version in TemplatesService.HYDRATED_ENTITY_VIEWS:
            assert (entry_id, version) in shipped, f"{entry_id}@{version} is not in the catalog"

    def test_entity_views_hydrate_after_the_entity_type_schemas(self, app, env):
        """Ordering in the ENTRY LIST, because the engine's dependency graph is
        per-entry and cannot express a cross-entry edge. A view whose type has not
        reached the projection 404s."""
        entries = _hydration_entries(_template(app, env))
        views = {entry_id for entry_id, _ in TemplatesService.HYDRATED_ENTITY_VIEWS}
        first_view = next(i for i, e in enumerate(entries) if e["entry_id"] in views)
        # Everything from the first view on is a view: nothing that could feed the
        # projection is allowed to land after one.
        assert all(e["entry_id"] in views for e in entries[first_view:]), [
            e["entry_id"] for e in entries
        ]


class TestShippedPromptsAreHydrated:
    def test_the_prompts_ride_the_resource_plane_first(self, app, env):
        """A hydrated pipeline binds its prompt by slug and dereferences it at
        execution, so creation order is not a hard dependency — but a pipeline
        that can run before the prompt it names exists is a confusing first run,
        and the ordering costs nothing. Prompts therefore lead the list."""
        entries = _hydration_entries(_template(app, env))
        prompts = {entry_id for entry_id, _ in TemplatesService.HYDRATED_PROMPTS}
        # None is hydrated since image-topic-summary left with agent-topic-extraction;
        # the rule still binds the next one, and nothing else may lead the list as a
        # prompt meanwhile.
        if not prompts:
            shipped = {
                p.name
                for p in (
                    Path(__file__).resolve().parents[3] / "extensions/templates/resources/prompts"
                ).iterdir()
            }
            assert not {e["entry_id"] for e in entries} & shipped
            return
        leading = entries[: len(prompts)]
        assert {e["entry_id"] for e in leading} == prompts, [e["entry_id"] for e in entries]
        assert all(e["plane"] == "resource" for e in leading)

    def test_every_hydrated_pipeline_slug_binding_names_a_hydrated_prompt(self, app, env):
        """The contract between the two lists: a hydrated pipeline's node may bind a
        shipped prompt by slug only if that prompt is hydrated too, or the first
        execution on a fresh account fails PROMPTS-001."""
        import json as _json

        from template_sources import resource_dir

        repo_root = Path(__file__).resolve().parents[3]
        shipped_prompts = {
            p.name for p in (repo_root / "extensions/templates/resources/prompts").iterdir()
        }
        hydrated_prompts = {entry_id for entry_id, _ in TemplatesService.HYDRATED_PROMPTS}
        for template_id, version in TemplatesService.HYDRATED_PIPELINE_TEMPLATES:
            body = _json.loads(
                (resource_dir(repo_root, template_id, version) / "body.json").read_text()
            )
            for node in body.get("nodes", []):
                ref = ((node.get("configuration") or {}).get("prompt") or {}).get("promptId")
                if ref in shipped_prompts:
                    assert ref in hydrated_prompts, (
                        f"{template_id}@{version} binds shipped prompt {ref!r} by slug, "
                        "which is not in TemplatesService.HYDRATED_PROMPTS"
                    )

    def test_the_pinned_prompt_versions_are_the_ones_the_catalog_ships(self, app, env):
        repo_root = Path(__file__).resolve().parents[3]
        for entry_id, version in TemplatesService.HYDRATED_PROMPTS:
            folder = repo_root / "extensions/templates/resources/prompts" / entry_id / version
            assert (folder / "manifest.yaml").is_file(), (
                f"{entry_id}@{version} is not in the catalog"
            )

    def test_every_seed_carries_the_target_tenant(self, app, env):
        """The tenant is stamped by the STACK, per entry — "which tenant" is the
        caller's parameter, not the content's property. The SYSTEM partition is
        reached by the definition's own ``scope`` plus the ``?scope=`` selector, so
        no per-entry tenant override is needed and none was added."""
        entries = _hydration_entries(_template(app, env))
        for entry in entries:
            assert entry["tenant_id"] == "default", entry
            assert entry["tenant_id"].lower() not in {"system", "platform"}, entry

    def test_the_entity_view_bodies_reach_the_catalog_bundle(self, app, env):
        """``bundle_hash`` is what makes a CORRECTED body at an UNCHANGED version
        re-run the CR at all, and it is computed over the catalog bundle — so a seed
        absent from that bundle would be a seed whose fixes never deploy."""
        _template(app, env)
        entries = json.loads((_SEED_HANDLER_DIR / "catalog-manifest.json").read_text())["entries"]
        bundled = {e["id"] for e in entries}
        for entry_id, _version in TemplatesService.HYDRATED_ENTITY_VIEWS:
            assert entry_id in bundled, entry_id

    def test_every_hydrated_entity_view_is_marked_fit_and_selected(self):
        """The entity-view set is derived (R6); each entry's manifest carries both markers."""
        import yaml

        for entry_id, version in TemplatesService.HYDRATED_ENTITY_VIEWS:
            manifest = yaml.safe_load(
                resource_dir(_REPO_ROOT, entry_id, version).joinpath("manifest.yaml").read_text()
            )
            hyd = manifest["spec"]["hydration"]
            assert hyd.get("auto") is True and hyd.get("platform") is True, (entry_id, version)


class TestHydrationFailureAlarm:
    """Detection. A stack-failing custom resource is not detection: it tells whoever
    ran the deploy, at deploy time, and says nothing about a seed that goes missing
    afterwards."""

    def test_the_alarm_exists_on_an_explicit_metric(self, template):
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "AlarmName": "mlake-dev-hydration-failures",
                    "Namespace": "MediaLake/Hydration",
                    "MetricName": "HydrationFailures",
                    "Statistic": "Sum",
                    "Threshold": 1,
                    "ComparisonOperator": "GreaterThanOrEqualToThreshold",
                    "TreatMissingData": "breaching",
                    "Dimensions": [{"Name": "Environment", "Value": "dev"}],
                }
            ),
        )

    def test_the_metric_names_match_the_handler_that_publishes_them(self) -> None:
        """The stack and the Lambda asset cannot import each other, so the two
        constants are duplicated. This is the assertion that keeps them one decision
        — an alarm watching a metric nothing publishes is worse than no alarm."""
        from stacks.pipeline_hydration_stack import (
            HYDRATION_FAILURES_METRIC,
            HYDRATION_METRIC_NAMESPACE,
        )

        source = (_HYDRATION_HANDLER_DIR / "handler.py").read_text(encoding="utf-8")
        assert f'METRIC_NAMESPACE = "{HYDRATION_METRIC_NAMESPACE}"' in source
        assert f'FAILURES_METRIC = "{HYDRATION_FAILURES_METRIC}"' in source

    def test_the_alarm_period_matches_the_sweep_cadence(self, template):
        """``TreatMissingData.BREACHING`` is what turns "hydration stopped
        reporting" into an alarm — which means the evaluation period must be at
        least the sweep's cadence, or a healthy deployment alarms between sweeps."""
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        periods = {
            res["Properties"]["Period"]
            for res in alarms.values()
            if res["Properties"].get("MetricName") == "HydrationFailures"
        }
        assert periods == {TemplatesService.HYDRATION_SWEEP_SCHEDULE_HOURS * 3600}

    def test_the_publishers_are_scoped_to_the_hydration_namespace(self, template):
        """``cloudwatch:PutMetricData`` takes no resource ARN, so the namespace
        condition is the only scoping available — without it, "may publish a metric"
        means "may publish into every namespace an alarm already watches"."""
        policies = template.find_resources("AWS::IAM::Policy")
        statements = [
            statement
            for policy in policies.values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if "cloudwatch:PutMetricData"
            in (
                [statement.get("Action")]
                if isinstance(statement.get("Action"), str)
                else statement.get("Action", [])
            )
        ]
        assert len(statements) == 2, "the deploy CR and the sweep both publish"
        for statement in statements:
            assert statement["Condition"] == {
                "StringEquals": {"cloudwatch:namespace": "MediaLake/Hydration"}
            }, statement


class TestReconciliationSweep:
    """Remediation. Scheduled, and it re-invokes the SAME route the deploy calls."""

    def test_the_sweep_lambda_exists_on_the_shared_asset(self, template):
        template.has_resource_properties(
            "AWS::Lambda::Function",
            Match.object_like(
                {
                    "FunctionName": "mlake-dev-hydration-sweep",
                    "Handler": "sweep.handler",
                    "Environment": {
                        "Variables": Match.object_like(
                            {
                                # The consolidated base-URL variable. The older
                                # per-service spelling is in `FORBIDDEN_ENV_NAMES`
                                # (tests/test_service_url_consolidation.py), and `sweep.py`
                                # imports from `handler`, which reads this name and raises
                                # without it.
                                "PLATFORM_API_BASE_URL": Match.any_value(),
                                "ENVIRONMENT": "dev",
                            }
                        )
                    },
                }
            ),
        )

    def test_the_schedule_carries_the_entry_list(self, app, env):
        """The entries ride the rule's own Input, generated from the SAME seeder
        property the deploy-time CR uses — so the two cannot disagree about what the
        deployment promises, and no 4 KB environment-variable budget sits between
        them."""
        template = _template(app, env)
        rules = template.find_resources("AWS::Events::Rule")
        scheduled = [
            res["Properties"]
            for res in rules.values()
            if res["Properties"].get("Name") == "mlake-dev-hydration-sweep"
        ]
        assert len(scheduled) == 1, rules
        rule = scheduled[0]
        assert rule["ScheduleExpression"] == (
            f"rate({TemplatesService.HYDRATION_SWEEP_SCHEDULE_HOURS} hours)"
        )
        payload = json.loads(rule["Targets"][0]["Input"])
        assert {(e["entry_id"], e["version"]) for e in payload["entries"]} == {
            *((e, v) for e, v in TemplatesService.HYDRATED_PROMPTS),
            *((e, v) for e, v in TemplatesService.HYDRATED_PIPELINE_TEMPLATES),
            *((e, v) for e, v in TemplatesService.HYDRATED_STARTER_PACKS),
            *((e, v) for e, v in TemplatesService.HYDRATED_ENTITY_VIEWS),
        }

    def test_the_sweep_reaches_the_api_and_nothing_else(self, template):
        """The sweep must borrow the installer's authority by calling
        ``POST /templates/hydrate``, never by minting it. So its only grants are
        ``execute-api:Invoke`` and the namespaced metric publish — no DynamoDB, no
        lambda:InvokeFunction."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Sid": "HydrationSweepInvokeSharedApi",
                                    "Action": "execute-api:Invoke",
                                    "Effect": "Allow",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_the_sweep_calls_the_route_and_mints_no_identity(self) -> None:
        """Read from the source, because it is the property that matters and it is
        invisible in a synthed template: the sweep imports the custom resource's own
        reconcile loop, so it goes through ``POST /templates/hydrate`` — the only
        module allowed to construct ``Actor(system_installer=True)``."""
        source = (_HYDRATION_HANDLER_DIR / "sweep.py").read_text(encoding="utf-8")
        assert "from handler import" in source
        assert "_reconcile" in source
        # The constructor spelling, matching the scan in
        # `backend/tests/templates/api/test_hydration_route.py` — the prose in this
        # module's docstring names the rule and must not trip its own assertion.
        assert "system_installer=True" not in source
        assert "system_actor=True" not in source
        assert "boto3" not in source

    def test_the_sweep_shares_the_deploy_time_asset(self, template):
        """One asset, two handlers — asserted by asset key, not by inspection.

        A sweep with its own copy of the signed client would be a second hydration
        mechanism whose drift from the first nothing detects, and the second place a
        private installer identity could grow. Identical asset keys are the proof
        that the two entry points are the same code.
        """
        functions = [
            res["Properties"] for res in template.find_resources("AWS::Lambda::Function").values()
        ]
        by_name = {
            props.get("FunctionName"): props
            for props in functions
            if isinstance(props.get("FunctionName"), str)
        }
        sweep = by_name["mlake-dev-hydration-sweep"]
        instantiate = by_name["mlake-dev-pipeline-hydration-instantiate"]
        assert sweep["Handler"] == "sweep.handler"
        assert instantiate["Handler"] == "handler.handler"
        assert sweep["Code"]["S3Key"] == instantiate["Code"]["S3Key"]


class TestReframeDisabled:
    """``reframe.enabled: false`` drops the reframe default pipelines, nothing else."""

    def test_every_reframe_pipeline_is_a_hydrated_default(self) -> None:
        # A renamed or retired template would otherwise leave the switch silently inert.
        hydrated = {entry_id for entry_id, _ in TemplatesService.HYDRATED_PIPELINE_TEMPLATES}
        assert hydrated >= TemplatesService.REFRAME_PIPELINE_TEMPLATE_IDS

    def test_default_hydrates_them(self, template: Template) -> None:
        ids = {e["entry_id"] for e in _hydration_entries(template)}
        assert ids >= TemplatesService.REFRAME_PIPELINE_TEMPLATE_IDS

    def test_off_drops_only_them(self, template: Template) -> None:
        stack = PipelineHydrationStack(
            App(),
            "PipelineHydration-dev",
            props=PipelineHydrationStackProps(
                environment="dev",
                resource_prefix="mlake",
                reframe_enabled=False,
            ),
            env=Environment(account="123456789012", region="us-east-1"),
        )
        off = {(e["plane"], e["entry_id"]) for e in _hydration_entries(Template.from_stack(stack))}
        on = {(e["plane"], e["entry_id"]) for e in _hydration_entries(template)}
        dropped = {entry_id for _, entry_id in on - off}
        assert dropped == set(TemplatesService.REFRAME_PIPELINE_TEMPLATE_IDS)
        assert off <= on


class TestEveryAlarmNotifies:
    """An alarm without an action changes state and tells no one."""

    def test_every_alarm_has_an_alarm_action(self, template):
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert alarms
        for logical_id, alarm in alarms.items():
            assert alarm["Properties"].get("AlarmActions"), logical_id
