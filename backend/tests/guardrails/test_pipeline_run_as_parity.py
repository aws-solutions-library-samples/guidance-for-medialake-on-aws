"""Guardrail: the pieces of "who a pipeline acts as" agree across the packages that cannot
import each other (design: pipeline-run-as).

Four writers and one reader share a handful of names, and none of them can import another:
the node middleware layer names the run in a header, the trigger worker and the deploy
worker write who started a run, the Pipelines API writes the run-as on the pipeline's row,
the custom authorizer (bundled on its own) reads all of it, and Collections and the shared
middleware carry the outcome as ``actorKind``. A rename on one side would not fail any
package's own tests: the node would send a header nobody reads, or the authorizer would
look for an attribute nobody writes, and every pipeline would quietly act as itself.
"""

from __future__ import annotations

import ast
import pathlib

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
_AUTHORIZER = REPO_ROOT / "backend/src/auth/custom_authorizer"
_PIPELINES = REPO_ROOT / "backend/src/pipelines"
_NODE_CORE = REPO_ROOT / "layers/node-middleware-python/python/medialake_node_core"
_SHARED = REPO_ROOT / "layers/shared-utilities/python/shared_utilities"
_COLLECTIONS = REPO_ROOT / "backend/src/collections"


def _constants(path: pathlib.Path) -> dict[str, object]:
    """Module-level ``NAME = <literal>`` assignments of a source file."""
    found: dict[str, object] = {}
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                try:
                    found[target.id] = ast.literal_eval(node.value)
                except ValueError:
                    continue
    return found


def test_the_node_names_its_run_in_the_header_the_authorizer_reads():
    node = _constants(_NODE_CORE / "http_client.py")["EXECUTION_ID_HEADER"]
    authorizer = _constants(_AUTHORIZER / "pipeline_actor.py")["EXECUTION_ID_HEADER"]
    assert node == authorizer == "X-ML-Execution-Id"


def test_the_js_node_middleware_names_its_run_the_same_way():
    """A JS node that reaches Collections must be decided as its run's starter too. The JS
    layer sends the header from ``signedFetch``, its one egress point, and learns the run
    from the scope ``nodeHandler`` opens; drop either and a JS node quietly acts as the
    pipeline's run-as, or as the pipeline itself."""
    js = REPO_ROOT / "layers/node-middleware-js/nodejs/node_middleware"
    authorizer = _constants(_AUTHORIZER / "pipeline_actor.py")["EXECUTION_ID_HEADER"]
    http = (js / "http.ts").read_text(encoding="utf-8")
    assert f'export const EXECUTION_ID_HEADER = "{authorizer}";' in http
    assert "baseHeaders[EXECUTION_ID_HEADER] = executionId" in http
    assert "runWithExecution(ctx.execution_id" in (js / "index.ts").read_text(encoding="utf-8")


def test_the_authorizer_reads_the_run_as_where_the_repository_stores_it():
    """The run-as has one home: two attributes on the pipeline's row. The repository
    writes them and the authorizer reads them by name, from the row's own key."""
    repository = (_PIPELINES / "infra/repositories.py").read_text(encoding="utf-8")
    actor = (_AUTHORIZER / "pipeline_actor.py").read_text(encoding="utf-8")
    for attribute in ("run_as_kind", "run_as_id"):
        assert f'"{attribute}"' in repository, attribute
        assert f'row.get("{attribute}")' in actor, attribute
    assert 'ProjectionExpression="pipeline_id, run_as_kind, run_as_id"' in actor
    assert 'return f"PIPELINE#{pipeline_id}"' in repository
    assert 'Key={"PK": f"TENANT#{tenant_id}", "SK": f"PIPELINE#{pipeline_id}"}' in actor


def test_the_run_as_is_never_copied_anywhere_a_copy_could_go_stale():
    """No role tag, no mark on the row, no sync: a second copy is how a cleared run-as
    kept lending access for minutes after the save."""
    sources = {
        path: path.read_text(encoding="utf-8")
        for path in (
            _PIPELINES / "infra/provisioner.py",
            _PIPELINES / "workers/deploy_pipeline/handler.py",
            _PIPELINES / "api/routes/_run_as.py",
            _PIPELINES / "api/routes/update_pipeline.py",
            _PIPELINES / "domain/run_as.py",
            _AUTHORIZER / "caller_binding.py",
        )
    }
    for path, source in sources.items():
        for gone in ("RunAsKind", "RunAsId", "sync_run_as", "run_as_on_role", "run_as_sync"):
            assert gone not in source, f"{gone} is back in {path.name}"
    for path in (_PIPELINES / "infra/provisioner.py", _AUTHORIZER / "caller_binding.py"):
        assert "run_as" not in sources[path], f"{path.name} handles a run-as again"


def test_the_run_as_kinds_are_the_actor_kinds_a_person_or_team_can_be():
    pipelines = _constants(_PIPELINES / "domain/run_as.py")
    actor = _constants(_AUTHORIZER / "pipeline_actor.py")
    assert (pipelines["RUN_AS_USER"], pipelines["RUN_AS_TEAM"]) == (
        actor["ACTOR_USER"],
        actor["ACTOR_TEAM"],
    )


def test_both_writers_of_the_starter_use_the_attribute_the_authorizer_reads():
    attribute = "started_by_user_id"
    for writer in (
        _PIPELINES / "workers/trigger/handler.py",
        _PIPELINES / "infra/repositories.py",
    ):
        assert f'"{attribute}"' in writer.read_text(encoding="utf-8"), writer.name
    reader = (_AUTHORIZER / "pipeline_actor.py").read_text(encoding="utf-8")
    assert attribute in reader


def test_the_statuses_that_end_a_run_are_the_executions_own():
    """A run that ended no longer acts for its starter. The authorizer's list must be
    every ``ExecutionStatus`` except ``running``, or a new terminal status would leave
    ended runs able to act."""
    source = (_PIPELINES / "domain/models.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    statuses: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ExecutionStatus":
            for item in node.body:
                if isinstance(item, ast.Assign) and isinstance(item.value, ast.Constant):
                    statuses.add(str(item.value.value))
    assert "running" in statuses and len(statuses) > 1
    actor_source = (_AUTHORIZER / "pipeline_actor.py").read_text(encoding="utf-8")
    ended = None
    for node in ast.parse(actor_source).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_ENDED":
            ended = set(ast.literal_eval(node.value.args[0]))
    assert ended == statuses - {"running"}


def test_the_actor_kinds_agree_from_the_authorizer_to_collections():
    actor = _constants(_AUTHORIZER / "pipeline_actor.py")
    kinds = {actor["ACTOR_USER"], actor["ACTOR_TEAM"], actor["ACTOR_SERVICE"]}
    middleware = (_SHARED / "middleware.py").read_text(encoding="utf-8")
    for node in ast.parse(middleware).body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", "") == "_ACTOR_KINDS":
            assert set(ast.literal_eval(node.value.args[0])) == kinds
            break
    else:
        raise AssertionError("shared_utilities.middleware no longer defines _ACTOR_KINDS")
    collections = _constants(_COLLECTIONS / "domain/access.py")
    assert {
        collections["CALLER_USER"],
        collections["CALLER_TEAM"],
        collections["CALLER_SERVICE"],
    } == kinds


def test_the_context_field_has_one_spelling():
    assert 'alias="actorKind"' in (_AUTHORIZER / "models.py").read_text(encoding="utf-8")
    assert 'authorizer.get("actorKind")' in (_SHARED / "middleware.py").read_text(encoding="utf-8")


def test_the_authorizer_is_given_the_tables_the_actor_is_read_from():
    """An env name the stack does not set reads as "not configured", which is a 503 on
    every collections call a pipeline makes."""
    stack = (REPO_ROOT / "infra/stacks/api_stack.py").read_text(encoding="utf-8")
    actor = _constants(_AUTHORIZER / "pipeline_actor.py")
    for name in ("_EXECUTIONS_TABLE_ENV", "_PIPELINES_TABLE_ENV", "_TEAMS_TABLE_ENV"):
        assert f'"{actor[name]}":' in stack, actor[name]
