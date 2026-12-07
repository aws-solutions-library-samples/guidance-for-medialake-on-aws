#!/usr/bin/env python3
"""Generate source-backed API documentation for every API-bearing domain.

Python services
---------------
Routes are AST-extracted from ``backend/src/<service>/api``. Request models
are resolved from every production Python module in that service (not only
``api/models.py``), which covers domain-owned request models. For each unique
method/path the generated section provides:

* an organized resource table;
* path/query/body inputs;
* an HTTP request example for every route;
* the actual response mechanism (``json_response``, direct/delegated return,
  or multiple branches), literal or dynamic status, and a non-fabricated
  response example.

TypeScript models service
-------------------------
The authoritative route table is parsed from ``models/api/router.ts``. Handler
imports map routes to files; Zod schema names are read from ``safeParse`` calls
and linked to ``api/models.ts``. The external ``/v1/models`` prefix is restored
(the router strips it before dispatch).

Examples intentionally use placeholders when code constrains only a type.
Generated sections are idempotent via marker comments.
"""

import ast
import html
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from domain_pages import api_packages, page_for  # noqa: E402

SRC = Path("backend/src")
OKF = Path("openwiki/domains")
BEGIN = "<!-- generated:api:begin -->"
END = "<!-- generated:api:end -->"
METHODS = {"get", "post", "put", "patch", "delete"}
ORDER = {"GET": 0, "POST": 1, "PUT": 2, "PATCH": 3, "DELETE": 4}



#: A route summary is published. Docstrings often cite the planning documents a route came
#: from — "(segments plan)", "(F1/F3/F8)", "(FR-14, AD-12)",
#: "(design notes)" — which mean nothing outside the team, so a parenthetical made of
#: such references is dropped from the summary. The docstring itself is left alone.
_PLANNING_REF = re.compile(
    r"§\s*\d|\b(?:D|F|R|AC)\d+(?:\.\d+)*\b|\b(?:AD|FR|NFR|ADR|US|WST|REQ)-\d+|"
    r"\b(?:spec|plan|design|task|phase|epic|story)\b|PLAN\.md",
    re.I,
)


def public_purpose(text: str) -> str:
    def drop(m: re.Match) -> str:
        return "" if _PLANNING_REF.search(m.group(1)) else m.group(0)

    out = re.sub(r"\s*\(([^()]*)\)", drop, text)
    return re.sub(r"\s+([.;:,])", r"\1", out).strip()


def to_camel(value):
    parts = value.split("_")
    return parts[0] + "".join(part.title() for part in parts[1:])


def safe_unparse(node):
    try:
        return ast.unparse(node)
    except Exception:
        return "<expression>"


def concise(value, limit=100):
    value = " ".join(str(value).split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def literal_default(node):
    try:
        return ast.literal_eval(node)
    except Exception:
        return None


def load_python_models(service_dir):
    """Return class -> Pydantic-like field metadata from all production files."""
    models = {}
    for file in service_dir.rglob("*.py"):
        if "tests" in file.parts or "__pycache__" in file.parts:
            continue
        try:
            tree = ast.parse(file.read_text())
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            fields = []
            for stmt in node.body:
                if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                    continue
                name = stmt.target.id
                annotation = safe_unparse(stmt.annotation)
                required, pattern, default = True, None, None
                value = stmt.value
                if isinstance(value, ast.Call) and getattr(
                    value.func, "id", getattr(value.func, "attr", "")
                ) == "Field":
                    if value.args:
                        first = value.args[0]
                        if not (isinstance(first, ast.Constant) and first.value is Ellipsis):
                            required, default = False, literal_default(first)
                    for kw in value.keywords:
                        if kw.arg == "pattern" and isinstance(kw.value, ast.Constant):
                            pattern = kw.value.value
                        elif kw.arg == "default":
                            required, default = False, literal_default(kw.value)
                        elif kw.arg == "default_factory":
                            required = False
                            factory = safe_unparse(kw.value)
                            default = [] if factory in ("list", "set", "tuple") else {}
                elif value is not None:
                    required, default = False, literal_default(value)
                wire_name = to_camel(name)
                if isinstance(value, ast.Call):
                    for kw in value.keywords:
                        if kw.arg in ("alias", "validation_alias") and isinstance(
                            kw.value, ast.Constant
                        ) and isinstance(kw.value.value, str):
                            wire_name = kw.value.value
                fields.append(
                    {"name": name, "wire_name": wire_name,
                     "annotation": annotation, "required": required,
                     "pattern": pattern, "default": default}
                )
            if fields:
                models[node.name] = {
                    "fields": fields,
                    "bases": [safe_unparse(base) for base in node.bases],
                    "source": file.as_posix(),
                }
    # Materialize inherited request fields, preserving subclass overrides.
    def resolved_fields(name, trail=None):
        trail = set(trail or ())
        if name in trail or name not in models:
            return []
        trail.add(name)
        inherited = []
        for base in models[name].get("bases", []):
            inherited.extend(resolved_fields(base, trail))
        merged = {field["name"]: field for field in inherited}
        merged.update({field["name"]: field for field in models[name]["fields"]})
        return list(merged.values())

    for name in list(models):
        models[name]["fields"] = resolved_fields(name)
    return models


def example_value(name, annotation, pattern, models, depth=0):
    if pattern:
        match = re.match(r"^\^?\(?([^)|]+)\|", pattern)
        if match:
            return match.group(1)
    compact = annotation.replace(" ", "")
    if compact.startswith(("list[", "List[", "set[", "Sequence[")):
        inner = compact[compact.index("[") + 1 : -1]
        return [example_value(name, inner, None, models, depth + 1)]
    if compact.startswith(("dict[", "Dict[", "Mapping[")) or compact == "dict":
        return {}
    core = compact.split("|")[0].replace("Optional[", "").rstrip("]")
    if core in models and depth < 3:
        return {
            field["wire_name"]: example_value(
                field["name"], field["annotation"], field["pattern"], models, depth + 1
            )
            for field in models[core]["fields"]
            if field["required"]
        }
    if core in ("int", "PositiveInt", "NonNegativeInt"):
        return 1
    if core in ("float", "Decimal"):
        return 1.0
    if core == "bool":
        return True
    if name.endswith("_id"):
        return f"{name[:-3]}-123"
    if name.endswith(("_at", "timestamp")):
        return "2026-09-06T12:00:00Z"
    return f"<{name}>"


def status_expression(call):
    status = "200"
    for kw in call.keywords:
        if kw.arg != "status_code":
            continue
        node = kw.value
        if isinstance(node, ast.Constant):
            status = str(node.value)
        elif isinstance(node, ast.IfExp):
            status = f"{safe_unparse(node.body)} or {safe_unparse(node.orelse)} (conditional)"
        else:
            status = f"dynamic: {safe_unparse(node)}"
    return status


def response_info(function):
    class Visitor(ast.NodeVisitor):
        def __init__(self, root):
            self.root = root
            self.json_calls = []
            self.returns = []

        def visit_FunctionDef(self, node):
            if node is self.root:
                self.generic_visit(node)

        def visit_AsyncFunctionDef(self, node):
            if node is self.root:
                self.generic_visit(node)

        def visit_Call(self, node):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name == "json_response":
                data = safe_unparse(node.args[0]) if node.args else None
                for kw in node.keywords:
                    if kw.arg == "data":
                        data = safe_unparse(kw.value)
                self.json_calls.append((status_expression(node), data or "None"))
            self.generic_visit(node)

        def visit_Return(self, node):
            if node.value is not None:
                self.returns.append(safe_unparse(node.value))
            self.generic_visit(node)

    visitor = Visitor(function)
    visitor.visit(function)
    json_calls, direct_returns = visitor.json_calls, visitor.returns
    if json_calls:
        statuses = list(dict.fromkeys(status for status, _ in json_calls))
        data = list(dict.fromkeys(value for _, value in json_calls))
        return {
            "kind": "standard envelope",
            "status": " / ".join(statuses),
            "expression": " or ".join(concise(v) for v in data),
        }
    returns = list(dict.fromkeys(concise(value) for value in direct_returns))
    return {
        "kind": "delegated/direct",
        "status": "defined by return path",
        "expression": " or ".join(returns[:4]) or "implicit return",
    }


def query_inputs(function, functions, models, initial_query_vars=None, seen=None):
    """Extract wire query names from a route and local helpers it calls."""
    names = []
    query_vars = set(initial_query_vars or ())
    seen = set(seen or ())
    if function.name in seen:
        return []
    seen.add(function.name)

    positional = [*function.args.posonlyargs, *function.args.args]
    defaults = [None] * (len(positional) - len(function.args.defaults)) + list(function.args.defaults)
    for arg, default in zip(positional, defaults):
        if isinstance(default, ast.Call) and getattr(
            default.func, "id", getattr(default.func, "attr", "")
        ) == "Query":
            names.append(arg.arg)
    for arg, default in zip(function.args.kwonlyargs, function.args.kw_defaults):
        if isinstance(default, ast.Call) and getattr(
            default.func, "id", getattr(default.func, "attr", "")
        ) == "Query":
            names.append(arg.arg)

    # Variables assigned from current_event.query_string_parameters are query maps.
    for node in ast.walk(function):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        value = node.value
        if value is None or "query_string_parameters" not in safe_unparse(value):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                query_vars.add(target.id)

    for node in ast.walk(function):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            if node.value.id in query_vars and isinstance(node.slice, ast.Constant):
                names.append(str(node.slice.value))
        if not isinstance(node, ast.Call):
            continue
        call_name = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if call_name in ("get_query_string_value", "get_query_string_values") and node.args:
            if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                names.append(node.args[0].value)
        if call_name == "get" and isinstance(node.func, ast.Attribute):
            receiver = node.func.value
            if isinstance(receiver, ast.Name) and receiver.id in query_vars and node.args:
                if isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    names.append(node.args[0].value)
        if call_name == "from_query_string" and node.args:
            if any(isinstance(arg, ast.Name) and arg.id in query_vars for arg in node.args):
                owner = safe_unparse(node.func.value) if isinstance(node.func, ast.Attribute) else ""
                if owner in models:
                    names.extend(field["wire_name"] for field in models[owner]["fields"])
        # Follow same-file helpers. If a query-map variable is passed in, mark
        # the corresponding helper parameter as a query map.
        if isinstance(node.func, ast.Name) and node.func.id in functions:
            helper = functions[node.func.id]
            helper_vars = set()
            helper_args = [*helper.args.posonlyargs, *helper.args.args]
            for index, arg in enumerate(node.args):
                if index < len(helper_args) and isinstance(arg, ast.Name) and arg.id in query_vars:
                    helper_vars.add(helper_args[index].arg)
            names.extend(query_inputs(helper, functions, models, helper_vars, seen))
    return list(dict.fromkeys(names))


def extract_python_routes(api_dir, models):
    routes = []
    for file in [api_dir / "handler.py", *sorted(api_dir.glob("routes/*.py"))]:
        if not file.exists() or file.name == "__init__.py":
            continue
        try:
            tree = ast.parse(file.read_text())
        except SyntaxError:
            continue
        module_doc = ast.get_docstring(tree) or ""
        functions = {
            node.name: node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for decorator in function.decorator_list:
                if not (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in METHODS
                    and decorator.args
                    and isinstance(decorator.args[0], ast.Constant)
                ):
                    continue
                method, path = decorator.func.attr.upper(), decorator.args[0].value
                purpose = public_purpose((ast.get_docstring(function) or module_doc or "").split("\n")[0])
                purpose = re.sub(r"^(GET|POST|PUT|DELETE|PATCH) \S+ [—-]+ ?", "", purpose).strip()
                body_model = None
                for node in ast.walk(function):
                    if not isinstance(node, ast.Call):
                        continue
                    name = getattr(node.func, "id", getattr(node.func, "attr", ""))
                    if name == "parse_request_body" and len(node.args) >= 2:
                        body_model = safe_unparse(node.args[1])
                routes.append(
                    {"method": method, "path": path, "purpose": purpose,
                     "model": body_model,
                     # snake_case and camelCase aliases of one parameter (a route reading
                     # both `tenant_id` and `tenantId`) are one wire input.
                     "query": list(dict.fromkeys(to_camel(q) for q in query_inputs(function, functions, models))),
                     "response": response_info(function), "source": file.as_posix()}
                )
    # A few routes are intentionally double-registered through compatibility wrappers.
    # Document each public method/path once, preferring the implementation with a body
    # model and then the richer purpose/response expression.
    unique = {}
    for route in routes:
        key = (route["method"], route["path"])
        score = (bool(route["model"]), len(route["response"]["expression"]), len(route["purpose"]))
        if key not in unique or score > unique[key][0]:
            unique[key] = (score, route)
    return [item[1] for item in unique.values()]


def path_example(path):
    def replace(match):
        name = match.group(1)
        if name in ("z", "x", "y", "n"):
            return "1"
        return f"{name.replace('_', '-')}-123"
    return re.sub(r"[<{]([A-Za-z0-9_]+)[>}]", replace, path)


def request_target(route, prefix=""):
    target = prefix + path_example(route["path"])
    if route["query"]:
        target += "?" + "&".join(f"{to_camel(name)}=<{to_camel(name)}>" for name in route["query"])
    return target


def body_example(model_name, models):
    if not model_name:
        return None, [], None
    model = models.get(model_name)
    if not model:
        return {"<payload>": f"Validated by {model_name}; model source unresolved"}, [], None
    required = [field for field in model["fields"] if field["required"]]
    body = {
        field["wire_name"]: example_value(
            field["name"], field["annotation"], field["pattern"], models
        )
        for field in required
    }
    optional = [field["wire_name"] for field in model["fields"] if not field["required"]]
    return body, optional, model["source"]


def response_example(response):
    expression = response["expression"]
    if response["kind"] == "standard envelope":
        return json.dumps(
            {"data": f"<result of {expression}>",
             "meta": {"requestId": "<request-id>", "timestamp": "<ISO-8601>"}},
            indent=2,
        )
    return f"<response returned by {expression}>"


def render_python(service, routes, models, packages=("api",)):
    groups = {}
    for route in routes:
        segment = route["path"].strip("/").split("/")[0] or "/"
        groups.setdefault(segment, []).append(route)
    sources = ", ".join(f"`backend/src/{service}/{p}/`" for p in packages)
    out = [BEGIN, "## API resources", "",
           f"**Source:** {sources} (AST-extracted; regenerate with "
           "`tools/knowledge/gen_api_docs.py`). Routes are grouped by top-level resource. "
           "Wire bodies use camelCase (`BaseRequest` `to_camel` aliases). A **standard envelope** "
           "response calls `json_response`; **delegated/direct** means the route returns another "
           "handler/helper or a raw response and the displayed expression is the authoritative "
           "implementation — it is not assumed to use the envelope.", ""]
    for segment in sorted(groups):
        group = sorted(groups[segment], key=lambda r: (r["path"], ORDER.get(r["method"], 9)))
        out += [f"### `/{segment}`", "", "| Method | Path | Purpose | Input | Response |",
                "|---|---|---|---|---|"]
        for route in group:
            inputs = []
            path_params = re.findall(r"[<{]([A-Za-z0-9_]+)[>}]", route["path"])
            if path_params:
                inputs.append("path: " + ", ".join(f"`{x}`" for x in path_params))
            if route["query"]:
                inputs.append("query: " + ", ".join(f"`{to_camel(x)}`" for x in route["query"]))
            if route["model"]:
                inputs.append(f"body: `{route['model']}`")
            response = route["response"]
            response_cell = f"{response['status']}; {response['kind']}"
            out.append(
                f"| {route['method']} | `{route['path']}` | {route['purpose'] or '—'} | "
                f"{'<br>'.join(inputs) if inputs else 'none'} | {response_cell} |"
            )
        out.append("")
        for route in group:
            body, optional, model_source = body_example(route["model"], models)
            target = request_target(route)
            out += ["<details>",
                    f"<summary><code>{route['method']} {html.escape(route['path'])}</code> — request/response example</summary>", "",
                    f"Source: `{route['source']}`", "", "**Request**", "", "```http",
                    f"{route['method']} {target} HTTP/1.1", "Authorization: Bearer <token>",
                    "Content-Type: application/json"]
            if body is not None:
                out += ["", json.dumps(body, separators=(",", ":"))]
            out += ["```", ""]
            if route["model"]:
                model_note = f"`{route['model']}`"
                if model_source:
                    model_note += f" from `{model_source}`"
                out.append(f"Body model: {model_note}. Required fields are shown above.")
                if optional:
                    out.append("Optional fields: " + ", ".join(f"`{name}`" for name in optional) + ".")
                out.append("")
            response = route["response"]
            out += [f"**Response — {response['status']} ({response['kind']})**", ""]
            language = "json" if response["kind"] == "standard envelope" else "text"
            out += [f"```{language}", response_example(response), "```", "",
                    f"Implementation result: `{response['expression']}`.", "", "</details>", ""]
    out.append(END)
    return "\n".join(out)


def parse_ts_route_table(service_dir):
    router = service_dir / "api/router.ts"
    text = router.read_text()
    imports = {}
    for match in re.finditer(
        r"import \{([^}]+)\} from './routes/([^']+)\.js';", text, re.S
    ):
        names, file = match.groups()
        for item in names.split(","):
            parts = re.split(r"\s+as\s+", item.strip())
            if not parts[0]:
                continue
            exported = parts[0]
            alias = parts[1] if len(parts) == 2 else exported
            imports[alias] = (exported, service_dir / f"api/routes/{file}.ts")
    routes = []
    for method, path, handler in re.findall(r"route\('([A-Z]+)', '([^']+)', (\w+)\)", text):
        exported, file = imports.get(handler, (handler, service_dir / f"api/routes/{handler}.ts"))
        route_text = file.read_text() if file.exists() else ""
        top_doc = re.search(r"/\*\*(.*?)\*/", route_text, re.S)
        purpose = ""
        if top_doc:
            lines = [re.sub(r"^\s*\*\s?", "", x).strip() for x in top_doc.group(1).splitlines()]
            purpose = next((line for line in lines if line), "")
        body_match = re.search(r"(\w+Schema)\.(?:safeParse|parse)\(body\)", route_text)
        schema = body_match.group(1) if body_match else None
        query_aliases = set(
            re.findall(
                r"(?:const|let)\s+(\w+)\s*=\s*event\.queryStringParameters", route_text
            )
        )
        query = []
        for name in re.findall(r"queryStringParameters\?\.([A-Za-z0-9_]+)", route_text):
            if name not in query:
                query.append(name)
        for alias_name in query_aliases:
            patterns = [
                rf"\b{re.escape(alias_name)}(?:\?\.)?\.([A-Za-z0-9_]+)",
                rf"\b{re.escape(alias_name)}\[['\"]([^'\"]+)['\"]\]",
            ]
            for pattern in patterns:
                for name in re.findall(pattern, route_text):
                    if name not in query:
                        query.append(name)
        query_schema = None
        for match in re.finditer(r"(\w+Schema)\.(?:safeParse|parse)\(([^)]*)\)", route_text):
            candidate, argument = match.groups()
            if "queryStringParameters" in argument or any(
                re.search(rf"\b{re.escape(alias_name)}\b", argument)
                for alias_name in query_aliases
            ):
                query_schema = candidate
                break
        # TypeScript utilities expose jsonResponse(data, statusCode=200) and
        # paginatedResponse(...)=200. Capture explicit numeric statuses without
        # pretending errorResponse branches are successful outcomes.
        json_count = len(re.findall(r"\bjsonResponse\(", route_text))
        explicit = re.findall(
            r"jsonResponse\([^;]*?,\s*(\d{3})\s*\)", route_text, re.S
        )
        statuses = list(dict.fromkeys(explicit))
        if json_count > len(explicit) or "paginatedResponse(" in route_text:
            statuses.insert(0, "200")
        response_kind = (
            "standard envelope"
            if json_count or "paginatedResponse(" in route_text
            else "delegated/direct"
        )
        routes.append({"method": method, "path": "/v1/models" + ("" if path == "/" else path),
                       "purpose": purpose, "model": schema, "query": query,
                       "query_schema": query_schema,
                       "status": " / ".join(dict.fromkeys(statuses)) if statuses else "defined by handler",
                       "response_kind": response_kind,
                       "handler": handler, "source": file.as_posix()})
    return routes


def zod_required_fields(schema_name, models_file):
    """Conservatively read root keys from a formatted z.object declaration.

    The source is Prettier-formatted. Root fields are exactly four spaces deeper
    than the `.object({` line; nested objects are deeper. This avoids treating
    braces inside regex literals or refinements as object delimiters.
    """
    if not schema_name:
        return [], []
    text = models_file.read_text()
    alias = re.search(rf"export const {re.escape(schema_name)}\s*=\s*(\w+Schema)\.", text)
    if alias:
        schema_name = alias.group(1)
    lines = text.splitlines()
    declaration = next(
        (i for i, line in enumerate(lines) if re.search(
            rf"export const {re.escape(schema_name)}\s*=", line
        )),
        None,
    )
    if declaration is None:
        return [], []
    object_line = None
    for i in range(declaration, min(declaration + 8, len(lines))):
        if re.search(r"(?:z\s*)?\.object\(\{", lines[i]) or "z.object({" in lines[i]:
            object_line = i
            break
    if object_line is None:
        return [], []
    object_indent = len(lines[object_line]) - len(lines[object_line].lstrip())
    field_indent = object_indent + 4
    fields = []
    current = None
    current_lines = []
    for line in lines[object_line + 1 :]:
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if indent <= object_indent and stripped.startswith(("})", "});", ".strict", ".superRefine")):
            break
        match = re.match(rf"^\s{{{field_indent}}}([A-Za-z_][A-Za-z0-9_]*):\s*(.*)", line)
        if match:
            if current is not None:
                fields.append((current, "\n".join(current_lines)))
            current, first = match.groups()
            current_lines = [first]
        elif current is not None:
            current_lines.append(stripped)
    if current is not None:
        fields.append((current, "\n".join(current_lines)))
    required, optional = [], []
    for name, expression in fields:
        target = optional if any(
            # `.prefault(` is zod 4's parsed default: the field may be omitted.
            token in expression
            for token in (".optional(", ".default(", ".prefault(", ".nullish(")
        ) else required
        target.append(name)
    return list(dict.fromkeys(required)), list(dict.fromkeys(optional))


def render_typescript_models(service_dir):
    routes = parse_ts_route_table(service_dir)
    models_file = service_dir / "api/models.ts"
    for route in routes:
        query_required, query_optional = zod_required_fields(
            route.get("query_schema"), models_file
        )
        route["query_required"] = query_required
        route["query_optional"] = query_optional
        route["query"] = list(
            dict.fromkeys(route["query"] + query_required + query_optional)
        )
    out = [BEGIN, "## API resources", "",
           "**Source:** `backend/src/models/api/router.ts` — the authoritative 39-route TypeScript "
           "dispatcher. External paths use `/v1/models`; the router strips that prefix before matching. "
           "Every handler is wrapped by TypeScript `apiMiddleware`. A **standard envelope** route "
           "calls the shared `jsonResponse` or `paginatedResponse` helper; **delegated/direct** "
           "means its success result is defined by the handler path. Zod schema names and required "
           "top-level fields are extracted from `api/models.ts`; composed schemas retain their named contract.", "",
           "### `/v1/models`", "", "| Method | Path | Purpose | Input | Status |", "|---|---|---|---|---|"]
    for route in routes:
        inputs = []
        params = re.findall(r"\{([^}]+)\}", route["path"])
        if params: inputs.append("path: " + ", ".join(f"`{p}`" for p in params))
        if route["query"]: inputs.append("query: " + ", ".join(f"`{q}`" for q in route["query"]))
        if route["model"]: inputs.append(f"body: `{route['model']}`")
        out.append(f"| {route['method']} | `{route['path']}` | {route['purpose'] or '—'} | "
                   f"{'<br>'.join(inputs) if inputs else 'none'} | {route['status']}; {route['response_kind']} |")
    out.append("")
    for route in routes:
        required, optional = zod_required_fields(route["model"], models_file)
        target = route["path"]
        for param in re.findall(r"\{([^}]+)\}", target):
            target = target.replace("{" + param + "}", f"{param}-123")
        if route["query"]:
            target += "?" + "&".join(f"{q}=<{q}>" for q in route["query"])
        body = {name: f"<{name}>" for name in required} if route["model"] else None
        out += ["<details>", f"<summary><code>{route['method']} {html.escape(route['path'])}</code> — request/response example</summary>", "",
                f"Source: `{route['source']}`", "", "**Request**", "", "```http",
                f"{route['method']} {target} HTTP/1.1", "Authorization: Bearer <token>",
                "Content-Type: application/json"]
        if body is not None: out += ["", json.dumps(body, separators=(",", ":"))]
        out += ["```", ""]
        if route["model"]:
            out.append(f"Body schema: `{route['model']}` in `backend/src/models/api/models.ts`. Required top-level fields shown above: " +
                       (", ".join(f"`{x}`" for x in required) if required else "schema is composed; follow the named schema") + ".")
            if optional: out.append("Optional top-level fields: " + ", ".join(f"`{x}`" for x in optional) + ".")
            out.append("")
        if route.get("query_schema"):
            query_fields = route["query_required"] + route["query_optional"]
            out.append(
                f"Query schema: `{route['query_schema']}` in `backend/src/models/api/models.ts`; "
                + (", ".join(f"`{name}`" for name in query_fields) if query_fields else "composed schema")
                + "."
            )
            out.append("")
        if route["response_kind"] == "standard envelope":
            response_language = "json"
            response_body = json.dumps(
                {"data": f"<result returned by {route['handler']}>",
                 "meta": {"requestId": "<request-id>", "timestamp": "<ISO-8601>"}},
                indent=2,
            )
        else:
            response_language = "text"
            response_body = f"<APIGatewayProxyResult returned by {route['handler']}>"
        out += [f"**Response — {route['status']} ({route['response_kind']})**", "",
                f"```{response_language}", response_body,
                "```", "", f"Handler: `{route['handler']}`; errors are normalized by `apiMiddleware`.", "", "</details>", ""]
    out.append(END)
    return routes, "\n".join(out)


def replace_generated(concept, block):
    text = concept.read_text()
    if BEGIN in text:
        text = re.sub(
            re.escape(BEGIN) + r".*?" + re.escape(END),
            lambda _match: block,
            text,
            flags=re.S,
        )
    else:
        text = text.rstrip() + "\n\n" + block + "\n"
    concept.write_text(text)


def main():
    total = 0
    unresolved = []
    for service_dir in sorted(SRC.iterdir()):
        api = service_dir / "api"
        concept = page_for(OKF / service_dir.name, "api")
        if not api.is_dir() or concept is None:
            continue
        if service_dir.name == "models":
            routes, block = render_typescript_models(service_dir)
            runtime = service_dir / "runtime"
            if (runtime / "api").is_dir():
                # The Python runtime-model API (modelctl-api) mounts under /models/runtime.
                rt_models = load_python_models(runtime)
                rt_routes = extract_python_routes(runtime / "api", rt_models)
                for route in rt_routes:
                    if route["model"] and route["model"] not in rt_models:
                        unresolved.append(f"models/runtime {route['method']} {route['path']}: {route['model']}")
                rt_block = render_python("models/runtime", rt_routes, rt_models)
                rt_block = rt_block.removeprefix(BEGIN).removesuffix(END).replace(
                    "## API resources", "## Runtime API resources", 1
                )
                block = block.removesuffix(END).rstrip("\n") + "\n\n" + rt_block.strip("\n") + "\n" + END
                total += len(rt_routes)
                print(f"models/runtime: {len(rt_routes)} Python routes")
            replace_generated(concept, block)
            total += len(routes)
            print(f"models: {len(routes)} TypeScript routes")
            continue
        models = load_python_models(service_dir)
        packages = api_packages(service_dir, OKF / service_dir.name)
        routes = [route for package in packages for route in extract_python_routes(package, models)]
        if not routes:
            continue
        for route in routes:
            if route["model"] and route["model"] not in models:
                unresolved.append(f"{service_dir.name} {route['method']} {route['path']}: {route['model']}")
        replace_generated(
            concept, render_python(service_dir.name, routes, models, [p.name for p in packages])
        )
        total += len(routes)
        print(f"{service_dir.name}: {len(routes)} unique Python routes")
    print(f"routes documented: {total}; unresolved body models: {len(unresolved)}")
    for issue in unresolved:
        print("UNRESOLVED", issue)
    if unresolved:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
