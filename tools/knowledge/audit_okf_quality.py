#!/usr/bin/env python3
"""Whole-corpus quality gate for the Media Lake OKF v0.2 bundle.

Run with:
  uv run --python 3.13 --with pyyaml --with jsonschema \
    python tools/knowledge/audit_okf_quality.py

Checks content properties not covered by validate_okf.py:
* Markdown fence/heading/marker integrity and meaningful descriptions;
* no lifecycle/status contradictions in the body;
* zero broken concept links and zero orphan concepts;
* exact source-to-doc API route parity (Python decorators + TS models router),
  one table row and one request/response details block per unique route;
* all 28 generated EventBridge examples validate against their JSON Schemas,
  including common.defs.schema.json references;
* generated sections carry no unresolved-model markers;
* pages in the documentation standard's layout follow ``openwiki/SCHEMA.md``
  (``doc_standard.py``): required sections and their order, diagrams, header and writing rules.

Mermaid diagrams are parsed by ``check_mermaid.mjs`` (``check_mermaid``).
"""

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import warnings
from collections import Counter
from pathlib import Path
from urllib.parse import unquote

import jsonschema
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from doc_standard import check_page  # noqa: E402
from domain_pages import api_packages, domain_pages  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
OKF = REPO / "openwiki"
METHODS = {"get", "post", "put", "patch", "delete"}


def fm_and_body(path):
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", path.read_text(), re.S)
    return (yaml.safe_load(match.group(1)), match.group(2)) if match else (None, path.read_text())


def python_routes(service):
    routes = set()
    packages = api_packages(REPO / "backend/src" / service, OKF / "domains" / service)
    paths = [p for api in packages for p in (api / "handler.py", *api.glob("routes/*.py"))]
    for path in paths:
        if not path.exists():
            continue
        try:
            tree = ast.parse(path.read_text())
        except SyntaxError:
            continue
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in function.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in METHODS
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                ):
                    routes.add((decorator.func.attr.upper(), decorator.args[0].value))
    return routes


def typescript_model_routes():
    text = (REPO / "backend/src/models/api/router.ts").read_text()
    return {
        (method, "/v1/models" + ("" if path == "/" else path))
        for method, path in re.findall(r"route\('([A-Z]+)', '([^']+)', \w+\)", text)
    }


def documented_routes(path):
    text = path.read_text()
    return set(re.findall(r"^\| (GET|POST|PUT|PATCH|DELETE) \| `([^`]+)`", text, re.M))


def check_markdown(errors, stats):
    for path in sorted(OKF.rglob("*.md")):
        text = path.read_text()
        rel = path.relative_to(OKF).as_posix()
        stats["markdown_files"] += 1
        stats["lines"] += len(text.splitlines())
        if text.count("```") % 2:
            errors.append(f"{rel}: unbalanced fenced code blocks")
        for begin, end, label in (
            ("<!-- generated:api:begin -->", "<!-- generated:api:end -->", "API"),
            (
                "<!-- generated:examples:begin -->",
                "<!-- generated:examples:end -->",
                "event example",
            ),
        ):
            if text.count(begin) != text.count(end):
                errors.append(f"{rel}: unbalanced {label} generation markers")
        levels = [len(value) for value in re.findall(r"^(#+) ", text, re.M)]
        if rel.startswith("records/"):  # migrated history keeps its original heading structure
            levels = []
        for before, after in zip(levels, levels[1:], strict=False):
            if after > before + 1:
                errors.append(f"{rel}: heading jump H{before} -> H{after}")
                break
        if path.name in ("index.md", "log.md", "INSTRUCTIONS.md"):
            continue
        fm, body = fm_and_body(path)
        if not fm:
            errors.append(f"{rel}: missing concept frontmatter")
            continue
        standard_errors = check_page(rel, fm, body)
        stats["standard_pages"] += 1 if fm.get("type", "").startswith("Domain ") and fm.get("type") != "Domain Service" else 0
        errors.extend(standard_errors)
        description = " ".join(str(fm.get("description") or "").split())
        if len(description) < 20:
            errors.append(f"{rel}: description is not meaningful: {description!r}")
        if not re.search(r"[.!?)]$", description):
            errors.append(f"{rel}: description appears truncated: {description!r}")
        if "**Status: draft.**" in body and fm.get("status") == "stable":
            errors.append(f"{rel}: body says draft but frontmatter status is stable")
        if "model source unresolved" in body:
            errors.append(f"{rel}: unresolved API body model marker")
        if fm.get("generated", {}).get("by") == "knowledge-maintainer/claude-fable-5":
            errors.append(f"{rel}: inaccurate generated.by actor")
        for source in fm.get("sources") or []:
            resource = source.get("resource", "") if isinstance(source, dict) else ""
            if not resource or resource.startswith(("http://", "https://")):
                continue
            raw = resource.split("#")[0].rstrip("/")
            if raw.startswith("repo://"):
                # OpenWiki's claims evidence: repository-root relative, written as a URI
                # (a TanStack route file `$assetId.tsx` arrives as `%24assetId.tsx`).
                target = REPO / unquote(raw[len("repo://") :])
            else:
                target = (OKF / raw.lstrip("/")) if raw.startswith("/") else (path.parent / raw)
            stats["source_resources"] += 1
            if not target.resolve().exists():
                errors.append(
                    f"{rel}: sources[].resource is broken under OKF relative-path semantics: "
                    f"{resource} -> {target.resolve()}"
                )
        for source_path in re.findall(r"^Source: `([^`]+)`$", body, re.M):
            stats["generated_source_citations"] += 1
            if not (REPO / source_path).exists():
                errors.append(f"{rel}: generated API source does not exist: {source_path}")


def check_graph(errors, stats):
    docs = [p for p in OKF.rglob("*.md") if p.name not in ("index.md", "log.md", "INSTRUCTIONS.md")]
    docset = {p.resolve() for p in docs}
    linked, outgoing = set(), {}
    for path in docs:
        _, body = fm_and_body(path)
        targets = set()
        for raw in re.findall(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)", body):
            if raw.startswith(("http://", "https://")):
                continue
            target = (
                (OKF / raw.lstrip("/")).resolve()
                if raw.startswith("/")
                else (path.parent / raw).resolve()
            )
            if target in docset:
                targets.add(target)
                linked.add(target)
            elif target.exists() and target.name in ("index.md", "log.md", "INSTRUCTIONS.md"):
                continue
            else:
                errors.append(f"{path.relative_to(OKF)}: broken link {raw}")
        outgoing[path.resolve()] = targets
    orphans = [p for p in docs if p.resolve() not in linked and not outgoing[p.resolve()]]
    for path in orphans:
        errors.append(f"{path.relative_to(OKF)}: orphan concept")
    stats["concepts"] = len(docs)
    stats["orphans"] = len(orphans)


def check_api(errors, stats):
    expected_total = 0
    services = 0
    for service, concept in domain_pages(OKF, "api"):
        if service == "models":
            # The TypeScript Models API plus the Python runtime-model API under /models/runtime.
            expected = typescript_model_routes() | python_routes("models/runtime")
        else:
            expected = python_routes(service)
        if not expected:
            continue
        services += 1
        actual = documented_routes(concept)
        missing, extra = expected - actual, actual - expected
        if missing:
            errors.append(f"{service}: undocumented routes: {sorted(missing)}")
        if extra:
            errors.append(f"{service}: documented routes absent from source: {sorted(extra)}")
        details = concept.read_text().count("<details>")
        if details != len(expected):
            errors.append(
                f"{service}: {details} request/response blocks for {len(expected)} routes"
            )
        expected_total += len(expected)
    stats["api_services"] = services
    stats["api_routes"] = expected_total


def check_events(errors, stats):
    schema_dir = REPO / "contracts/events"
    documents = {}
    for path in schema_dir.glob("*.schema.json"):
        schema = json.loads(path.read_text())
        documents[schema.get("$id", path.as_uri())] = schema
    count = 0
    warnings.filterwarnings("ignore", category=DeprecationWarning)
    for path in sorted((OKF / "contracts").glob("*.md")):
        if path.name == "index.md":
            continue
        schema_path = schema_dir / f"{path.stem}.schema.json"
        if not schema_path.exists():
            errors.append(f"{path.relative_to(OKF)}: no source JSON Schema")
            continue
        match = re.search(
            r"<!-- generated:examples:begin -->.*?```json\n(.*?)\n```", path.read_text(), re.S
        )
        if not match:
            errors.append(f"{path.relative_to(OKF)}: missing generated JSON example")
            continue
        instance = json.loads(match.group(1))
        schema = json.loads(schema_path.read_text())
        resolver = jsonschema.RefResolver.from_schema(schema, store=documents)
        try:
            jsonschema.Draft202012Validator(schema, resolver=resolver).validate(instance)
        except Exception as error:
            errors.append(f"{path.relative_to(OKF)}: invalid example: {str(error).splitlines()[0]}")
        count += 1
    stats["validated_event_examples"] = count


def check_mermaid(errors, stats):
    """Parse every Mermaid diagram with Mermaid's own parser (``check_mermaid.mjs``).

    The parser is a pinned Node dependency of ``tools/knowledge``. Without Node or its
    dependencies the check is skipped, unless ``KNOWLEDGE_REQUIRE_MERMAID=1`` (CI sets it).
    """
    tools = REPO / "tools/knowledge"
    required = os.environ.get("KNOWLEDGE_REQUIRE_MERMAID") == "1"
    if not (tools / "node_modules/mermaid").is_dir() or shutil.which("node") is None:
        if required:
            errors.append("mermaid: parser not installed (run `npm ci` in tools/knowledge)")
        else:
            print("NOTE: Mermaid diagrams not parsed (run `npm ci` in tools/knowledge to enable).")
        return
    result = subprocess.run(
        ["node", str(tools / "check_mermaid.mjs")], cwd=REPO, capture_output=True, text=True
    )
    for line in result.stdout.splitlines():
        if line.startswith("ERROR: "):
            errors.append(f"mermaid: {line[len('ERROR: '):]}")
    match = re.search(r"(\d+) diagram", result.stdout)
    stats["mermaid_diagrams"] = int(match.group(1)) if match else 0
    if result.returncode not in (0, 1):
        errors.append(f"mermaid: checker failed: {(result.stderr or result.stdout).strip()[:200]}")


def main():
    errors, stats = [], Counter()
    check_markdown(errors, stats)
    check_graph(errors, stats)
    check_api(errors, stats)
    check_events(errors, stats)
    check_mermaid(errors, stats)
    print("OKF quality audit:", ", ".join(f"{key}={value}" for key, value in sorted(stats.items())))
    if errors:
        for error in errors:
            print("ERROR:", error)
        print(f"OKF quality audit FAILED: {len(errors)} issue(s).")
        return 1
    print(
        "OKF quality audit passed: formatting, graph, API parity, descriptions, and payload schemas."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
