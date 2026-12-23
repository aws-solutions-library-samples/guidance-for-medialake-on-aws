"""Prompt body compiler — a purpose-built, single-pass parser/renderer.

Implements exactly the documented Handlebars-style subset and nothing more
:

    {{name}} / {{path.to.value}}        text substitution (dotted paths allowed)
    {{#if x}}...{{else}}...{{/if}}      conditional (truthiness of ``x``)
    {{#each xs}}...{{/each}}            iteration over LISTS and OBJECTS, with
                                        {{this}}, {{this.field}} and {{@index}}
    {{role "system"}}                   starts a new message with that role
    {{media name}} / {{media this}}     a media part for a media variable
    {{voice name}}                      a voice reference for a voice variable
    {{outputSchema}}                    the output schema rendered as text
    {{cache}}                           an explicit prompt-caching boundary
    {{> name}}                          RESERVED — rejected (including prompts
                                        is not available yet)

This is **not** Jinja2 or any general template engine. Rationale: no
sandbox-escape surface, precise line/column errors for the editor, and strictly
single-pass rendering — substituted variable values are **never** re-parsed as
template syntax (the core template-injection defense). Pure Python, no AWS
imports; property-tested with Hypothesis.

The compiler renders one body into a flat list of :class:`Piece`s — text runs,
media and voice references, role switches, cache markers, ``messages`` splices
and the output-schema placeholder — and knows nothing about the IR, modalities
or destinations. Assembling pieces into IR messages is the renderer's job
(``domain/renderer.py``).

"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from domain.errors import (
    PartialNotAvailableError,
    RenderedOutputTooLargeError,
    TemplateSyntaxError,
)

# Compiler bounds. These are SAFETY bounds, not product limits: each is sized so
# the compiler is never the thing that stops a prompt the rest of the platform can
# carry, while still refusing a render that would take the Lambda down.
#
# There is deliberately NO per-``#each`` item count. A 1,000-item cap used to sit
# here and refused any transcript over ~1,000 cues — an hour of speech — long
# before anything downstream had a problem with it. What the loop really costs is
# bounded by the two budgets below, both shared across the WHOLE render:
#
# * MAX_RENDER_ITERATIONS bounds work. Output alone cannot: a body that emits
#   nothing renders no bytes however often it runs, and nested ``#each`` over a
#   top-level variable multiplies (five levels over a 100-item list is 10^10
#   passes). A million is ~1 s of rendering and far past any list that fits the
#   6 MB request a variable value arrives in.
# * MAX_OUTPUT_BYTES bounds the result, counted as it is produced so an oversized
#   render fails as soon as it crosses the line instead of being built in memory
#   first. It is measured in SERIALIZED bytes — the JSON-escaped size the text
#   occupies in the compile response — because that response is what has to fit
#   the 6 MB Lambda payload limit, and non-ASCII text escapes to 2-3x its UTF-8
#   size there. 4 MiB leaves room for the envelope, schemas and metadata; it is
#   also about a million tokens, past every model context window the platform
#   routes to, so the model's window — not this — is the real ceiling.
MAX_RENDER_ITERATIONS = 1_000_000
MAX_NESTING_DEPTH = 5
MAX_OUTPUT_BYTES = 4 * 1024 * 1024

#: The roles ``{{role}}`` may start. ``tool`` turns come from a ``messages``
#: variable, never from authored text.
ROLES = ("system", "user", "assistant")

_TAG_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_IDENTIFIER_HEAD_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*")
_PATH_RE = re.compile(r"^(this|[a-zA-Z_][a-zA-Z0-9_]*)(\.[a-zA-Z_][a-zA-Z0-9_]*)*$")
_ROLE_ARG_RE = re.compile(r"""^(?:"([a-z]+)"|'([a-z]+)'|([a-z]+))$""")


# ---------------------------------------------------------------------------
# Public result types
# ---------------------------------------------------------------------------


@dataclass
class CompileError:
    """A single template error with 1-based line/column position."""

    message: str
    line: int
    column: int
    field: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "line": self.line,
            "column": self.column,
            "field": self.field,
        }


@dataclass
class ValidationResult:
    """Result of validating a body."""

    valid: bool = True
    errors: list[CompileError] = field(default_factory=list)
    warnings: list[CompileError] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "errors": [e.to_dict() for e in self.errors],
            "warnings": [w.to_dict() for w in self.warnings],
        }


@dataclass
class Piece:
    """One rendered unit of a body, in order.

    ``kind`` is one of:

    * ``text`` — ``value`` is the rendered text (already stringified, never re-parsed)
    * ``media`` — ``name`` is the variable path as written (``photo``, ``this``,
      ``this.image``), ``root`` the declared variable it belongs to, ``value`` the
      supplied media value (asset ref dict, URL string or ``None``)
    * ``voice`` — as ``media`` for a voice variable
    * ``messages`` — ``root`` is the ``messages`` variable, ``value`` its turns
    * ``role`` — ``value`` is the role to start a message with
    * ``cache`` — an explicit cache boundary
    * ``output_schema`` — where the output schema is to be rendered
    * ``first_variable`` — emitted once, immediately before the first construct
      whose output depends on a variable; marks the end of the fixed prefix
      (the automatic cache boundary)
    """

    kind: str
    value: Any = None
    name: str = ""
    root: str = ""


@dataclass
class DetectedVariable:
    """A variable the body references, with the construct that used it.

    ``usages`` is the set of constructs seen: ``text`` (``{{x}}``), ``condition``
    (``{{#if x}}``), ``list`` (``{{#each x}}``), ``media``, ``voice``. ``nested``
    lists the dotted item paths used under a ``{{#each}}`` of this variable
    (``frames`` for ``{{#each shots}}{{#each this.frames}}``), each with its
    construct, so the editor can offer an item shape.
    """

    name: str
    usages: set[str] = field(default_factory=set)
    nested: dict[str, set[str]] = field(default_factory=dict)
    line: int = 0
    column: int = 0


# ---------------------------------------------------------------------------
# Tokens / AST
# ---------------------------------------------------------------------------


@dataclass
class _Token:
    kind: str
    value: str
    line: int
    column: int


@dataclass
class _Node:
    kind: str  # text | var | index | if | each | role | media | voice | output_schema | cache
    value: str = ""
    line: int = 1
    column: int = 1
    body: list[_Node] = field(default_factory=list)
    else_body: list[_Node] = field(default_factory=list)


def _line_col(template: str, offset: int) -> tuple[int, int]:
    """Compute 1-based (line, column) for a character offset."""
    prefix = template[:offset]
    line = prefix.count("\n") + 1
    last_nl = prefix.rfind("\n")
    column = offset - last_nl
    return line, column


def _tokenize(template: str) -> list[_Token]:
    """Split a template into text and ``{{...}}`` tag tokens (single pass)."""
    tokens: list[_Token] = []
    pos = 0
    for match in _TAG_RE.finditer(template):
        start, end = match.span()
        if start > pos:
            text = template[pos:start]
            line, column = _line_col(template, pos)
            tokens.append(_Token("text", text, line, column))
        inner = match.group(1).strip()
        line, column = _line_col(template, start)
        tokens.append(_classify_tag(inner, line, column))
        pos = end
    if pos < len(template):
        line, column = _line_col(template, pos)
        tokens.append(_Token("text", template[pos:], line, column))
    return tokens


def _require_path(expr: str, construct: str, line: int, column: int) -> str:
    if not _PATH_RE.match(expr):
        raise TemplateSyntaxError(
            f"'{construct}' requires a variable path at line {line}, column {column}"
        )
    return expr


def _classify_tag(inner: str, line: int, column: int) -> _Token:
    """Classify the content of a ``{{...}}`` tag into a token."""
    if not inner:
        raise TemplateSyntaxError(f"Empty tag at line {line}, column {column}")
    if inner.startswith(">"):
        raise PartialNotAvailableError(line, column)
    if inner.startswith("#if"):
        cond = inner[3:].strip()
        if not cond:
            raise TemplateSyntaxError(f"'#if' requires a variable at line {line}, column {column}")
        return _Token("if_open", _require_path(cond, "#if", line, column), line, column)
    if inner.startswith("#each"):
        expr = inner[5:].strip()
        if not expr:
            raise TemplateSyntaxError(
                f"'#each' requires a list variable at line {line}, column {column}"
            )
        return _Token("each_open", _require_path(expr, "#each", line, column), line, column)
    if inner in ("/if", "else", "/each", "@index"):
        kind = {"/if": "if_close", "else": "else", "/each": "each_close", "@index": "index"}[inner]
        return _Token(kind, inner, line, column)
    if inner == "cache":
        return _Token("cache", inner, line, column)
    if inner == "outputSchema":
        return _Token("output_schema", inner, line, column)
    head, _, rest = inner.partition(" ")
    rest = rest.strip()
    if head == "role":
        m = _ROLE_ARG_RE.match(rest)
        role = next((g for g in m.groups() if g), None) if m else None
        if role not in ROLES:
            raise TemplateSyntaxError(
                f"'role' must be one of {', '.join(ROLES)} at line {line}, column {column}"
            )
        return _Token("role", role, line, column)
    if head in ("media", "voice"):
        if not rest:
            raise TemplateSyntaxError(
                f"'{head}' requires a variable at line {line}, column {column}"
            )
        return _Token(head, _require_path(rest, head, line, column), line, column)
    if inner.startswith(("#", "/")):
        raise TemplateSyntaxError(
            f"Unknown block tag '{{{{{inner}}}}}' at line {line}, column {column}"
        )
    if not _PATH_RE.match(inner):
        raise TemplateSyntaxError(
            f"Invalid expression '{{{{{inner}}}}}' at line {line}, column {column}"
        )
    return _Token("var", inner, line, column)


class _Parser:
    """Recursive-descent parser producing an AST from tokens."""

    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._i = 0

    def parse(self) -> list[_Node]:
        nodes, _ = self._parse_block(stop_kinds=set(), depth=0)
        return nodes

    def _parse_block(self, stop_kinds: set[str], depth: int) -> tuple[list[_Node], str | None]:
        if depth > MAX_NESTING_DEPTH:
            raise TemplateSyntaxError(
                f"Template nesting exceeds the maximum depth of {MAX_NESTING_DEPTH}"
            )
        nodes: list[_Node] = []
        while self._i < len(self._tokens):
            tok = self._tokens[self._i]
            if tok.kind in stop_kinds:
                self._i += 1
                return nodes, tok.kind
            self._i += 1
            if tok.kind in ("text", "var", "index", "role", "media", "voice", "cache"):
                nodes.append(_Node(tok.kind, tok.value, tok.line, tok.column))
            elif tok.kind == "output_schema":
                nodes.append(_Node("output_schema", tok.value, tok.line, tok.column))
            elif tok.kind == "if_open":
                nodes.append(self._parse_if(tok, depth))
            elif tok.kind == "each_open":
                nodes.append(self._parse_each(tok, depth))
            elif tok.kind in ("if_close", "each_close", "else"):
                raise TemplateSyntaxError(
                    f"Unexpected '{{{{{tok.value}}}}}' at line {tok.line}, column {tok.column}"
                )
        # EOF: callers detect an unterminated block via a ``None`` close kind and
        # raise with the opening tag's line/column for precise editor errors.
        return nodes, None

    def _parse_if(self, tok: _Token, depth: int) -> _Node:
        node = _Node("if", tok.value, tok.line, tok.column)
        body, closed = self._parse_block({"else", "if_close"}, depth + 1)
        node.body = body
        if closed == "else":
            else_body, closed2 = self._parse_block({"if_close"}, depth + 1)
            node.else_body = else_body
            if closed2 != "if_close":
                raise TemplateSyntaxError(
                    f"Unclosed '#if' opened at line {tok.line}, column {tok.column}"
                )
        elif closed != "if_close":
            raise TemplateSyntaxError(
                f"Unclosed '#if' opened at line {tok.line}, column {tok.column}"
            )
        return node

    def _parse_each(self, tok: _Token, depth: int) -> _Node:
        node = _Node("each", tok.value, tok.line, tok.column)
        body, closed = self._parse_block({"each_close"}, depth + 1)
        if closed != "each_close":
            raise TemplateSyntaxError(
                f"Unclosed '#each' opened at line {tok.line}, column {tok.column}"
            )
        node.body = body
        return node


def parse(template: str | None) -> list[_Node]:
    """Parse a body into its AST, raising :class:`TemplateSyntaxError` on malformed syntax."""
    if not template:
        return []
    return _Parser(_tokenize(template)).parse()


# ---------------------------------------------------------------------------
# Rendering (single pass — substituted values are never re-parsed)
# ---------------------------------------------------------------------------


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value)


def _resolve_path(path: str, variables: dict[str, Any], this_value: Any) -> Any:
    """Resolve a (possibly dotted) path against the scope."""
    if path == "this":
        return this_value
    if path.startswith("this."):
        return _navigate(this_value, path[len("this.") :])
    return _navigate(variables, path)


def _navigate(root: Any, dotted: str) -> Any:
    current = root
    for part in dotted.split("."):
        if isinstance(current, dict):
            current = current.get(part)
        else:
            return None
    return current


def _truthy(value: Any) -> bool:
    return bool(value)


class RenderBudget:
    """What one render may still spend: ``#each`` iterations and serialized output bytes.

    One budget is shared by everything a render produces (``renderer.render`` creates
    it), so the bounds cover the prompt as a whole.
    """

    def __init__(
        self,
        *,
        max_output_bytes: int = MAX_OUTPUT_BYTES,
        max_iterations: int = MAX_RENDER_ITERATIONS,
    ) -> None:
        self.max_output_bytes = max_output_bytes
        self.max_iterations = max_iterations
        self.output_bytes = 0
        self.iterations = 0

    def charge(self, text: str) -> None:
        """Charge ``text``'s serialized size."""
        if not text:
            return
        # json.dumps escapes exactly as the response encoder does (ASCII-only), and
        # escaping is per character, so the pieces' costs add up to the whole's.
        self.output_bytes += len(json.dumps(text)) - 2
        if self.output_bytes > self.max_output_bytes:
            raise RenderedOutputTooLargeError(
                f"Rendered output exceeds the maximum of {self.max_output_bytes} bytes "
                "(measured as serialized in the compile response)"
            )

    def emit(self, text: str, out: list[str]) -> None:
        """Append ``text`` to ``out``, charging its serialized size."""
        if not text:
            return
        self.charge(text)
        out.append(text)

    def iterate(self, count: int, name: str) -> None:
        """Charge ``count`` ``#each`` iterations over ``name`` before running them."""
        self.iterations += count
        if self.iterations > self.max_iterations:
            raise RenderedOutputTooLargeError(
                f"'#each {name}' takes the render past the maximum of "
                f"{self.max_iterations} iterations"
            )


class _Scope:
    """One ``#each`` level: the item, its index and the declared path of the list."""

    __slots__ = ("index", "item", "path")

    def __init__(self, item: Any, index: Any, path: str) -> None:
        self.item = item
        self.index = index
        self.path = path


def _root_of(path: str, scopes: list[_Scope]) -> str:
    """The declared variable a path belongs to, through ``this`` scopes.

    ``{{media this}}`` inside ``{{#each this.frames}}`` inside ``{{#each shots}}``
    belongs to ``shots``; the dotted item path is reported separately.
    """
    if path == "this" or path.startswith("this."):
        return scopes[-1].path.split(".")[0] if scopes else ""
    return path.split(".")[0]


class _Renderer:
    def __init__(
        self,
        variables: dict[str, Any],
        budget: RenderBudget,
        messages_names: frozenset[str],
    ) -> None:
        self.variables = variables
        self.budget = budget
        self.messages_names = messages_names
        self.pieces: list[Piece] = []
        self.first_variable_marked = False
        self._text: list[str] = []

    # -- piece assembly ------------------------------------------------------
    def _flush_text(self) -> None:
        if self._text:
            self.pieces.append(Piece("text", "".join(self._text)))
            self._text = []

    def _emit_text(self, text: str) -> None:
        if not text:
            return
        self.budget.charge(text)
        self._text.append(text)

    def _mark_variable(self) -> None:
        if not self.first_variable_marked:
            self.first_variable_marked = True
            self._flush_text()
            self.pieces.append(Piece("first_variable"))

    def _emit(self, piece: Piece) -> None:
        self._flush_text()
        self.pieces.append(piece)

    # -- walk ----------------------------------------------------------------
    def render(self, nodes: list[_Node]) -> list[Piece]:
        self._render_nodes(nodes, [])
        self._flush_text()
        return self.pieces

    def _resolve(self, path: str, scopes: list[_Scope]) -> Any:
        return _resolve_path(path, self.variables, scopes[-1].item if scopes else None)

    def _render_nodes(self, nodes: list[_Node], scopes: list[_Scope]) -> None:
        for node in nodes:
            kind = node.kind
            if kind == "text":
                self._emit_text(node.value)
            elif kind == "var":
                self._mark_variable()
                root = _root_of(node.value, scopes)
                if root in self.messages_names and not node.value.startswith("this"):
                    self._emit(
                        Piece("messages", self._resolve(node.value, scopes), node.value, root)
                    )
                else:
                    self._emit_text(_stringify(self._resolve(node.value, scopes)))
            elif kind == "index":
                self._mark_variable()
                self._emit_text("" if not scopes else _stringify(scopes[-1].index))
            elif kind == "if":
                self._mark_variable()
                branch = node.body if _truthy(self._resolve(node.value, scopes)) else node.else_body
                self._render_nodes(branch, scopes)
            elif kind == "each":
                self._mark_variable()
                seq = self._resolve(node.value, scopes)
                if isinstance(seq, dict):
                    items: list[tuple[Any, Any]] = list(seq.items())
                elif isinstance(seq, list):
                    items = list(enumerate(seq))
                else:
                    continue
                self.budget.iterate(len(items), node.value)
                declared = _declared_path(node.value, scopes)
                for index, item in items:
                    self._render_nodes(node.body, [*scopes, _Scope(item, index, declared)])
            elif kind in ("media", "voice"):
                self._mark_variable()
                self._emit(
                    Piece(
                        kind,
                        self._resolve(node.value, scopes),
                        _declared_path(node.value, scopes),
                        _root_of(node.value, scopes),
                    )
                )
            elif kind == "role":
                self._emit(Piece("role", node.value))
            elif kind == "cache":
                self._emit(Piece("cache"))
            elif kind == "output_schema":
                self._emit(Piece("output_schema"))


def _declared_path(path: str, scopes: list[_Scope]) -> str:
    """The declaration-space path of ``path``: ``this.frames`` under ``shots`` → ``shots.frames``."""
    if path == "this":
        return scopes[-1].path if scopes else "this"
    if path.startswith("this."):
        return f"{scopes[-1].path}.{path[len('this.') :]}" if scopes else path
    return path


def render_body(
    template: str | None,
    values: dict[str, Any],
    *,
    budget: RenderBudget | None = None,
    messages_names: frozenset[str] | set[str] = frozenset(),
) -> list[Piece]:
    """Compile and render a body against variable ``values`` into pieces.

    Single-pass: variable values are emitted as plain text and never re-parsed.
    Raises :class:`TemplateSyntaxError` (PROMPTS-006) on malformed syntax and
    :class:`RenderedOutputTooLargeError` (PROMPTS-016) when the render exceeds
    ``budget`` — a fresh one when none is given, a shared one when the caller is
    rendering a whole prompt. ``messages_names`` are the variables declared with
    type ``messages``; a reference to one becomes a ``messages`` piece instead of
    text, so the renderer can splice the turns.
    """
    if not template:
        return []
    nodes = parse(template)
    return _Renderer(values, budget or RenderBudget(), frozenset(messages_names)).render(nodes)


def render_text(
    template: str | None,
    values: dict[str, Any],
    budget: RenderBudget | None = None,
) -> str:
    """Render a body to a single string, keeping only its text.

    For text-only contexts (definition descriptions, metadata) where media, roles
    and cache markers have no meaning; they are dropped.
    """
    return "".join(
        p.value for p in render_body(template, values, budget=budget) if p.kind == "text"
    )


def estimate_tokens(text: str) -> int:
    """Heuristic token estimate (``ceil(chars / 4)``) — not a real tokenizer."""
    return -(-len(text) // 4)


# ---------------------------------------------------------------------------
# Detection and validation (used by draft save / validate / publish)
# ---------------------------------------------------------------------------

_USAGE_BY_KIND = {
    "var": "text",
    "if": "condition",
    "each": "list",
    "media": "media",
    "voice": "voice",
}


def _collect(
    nodes: list[_Node],
    found: dict[str, DetectedVariable],
    scopes: list[str],
) -> None:
    """Walk the AST, attributing every reference to its declared root variable."""
    for node in nodes:
        usage = _USAGE_BY_KIND.get(node.kind)
        if usage and node.value:
            path = node.value
            if path == "this" or path.startswith("this."):
                if scopes:
                    declared = scopes[-1] if path == "this" else f"{scopes[-1]}.{path[5:]}"
                    root, _, nested = declared.partition(".")
                    var = found.setdefault(
                        root, DetectedVariable(root, line=node.line, column=node.column)
                    )
                    if nested:
                        var.nested.setdefault(nested, set()).add(usage)
                    elif usage != "text":
                        # ``{{media this}}`` directly under ``{{#each frames}}``: the list
                        # items ARE the media, so the list variable is used as media.
                        var.nested.setdefault("", set()).add(usage)
                next_scopes = [*scopes, declared] if scopes and node.kind == "each" else scopes
            else:
                root, _, nested = path.partition(".")
                var = found.setdefault(
                    root, DetectedVariable(root, line=node.line, column=node.column)
                )
                if nested:
                    var.nested.setdefault(nested, set()).add(usage)
                else:
                    var.usages.add(usage)
                next_scopes = [*scopes, path] if node.kind == "each" else scopes
        else:
            next_scopes = scopes
        _collect(node.body, found, next_scopes)
        _collect(node.else_body, found, scopes)


def detect_variables(template: str | None) -> dict[str, DetectedVariable]:
    """Every root variable the body references, with how it is used.

    Raises :class:`TemplateSyntaxError` on malformed syntax; callers that want a
    report rather than an exception use :func:`validate_body`.
    """
    found: dict[str, DetectedVariable] = {}
    _collect(parse(template), found, [])
    return found


def count_constructs(template: str | None) -> dict[str, int]:
    """How many ``role``, ``cache`` and ``outputSchema`` tags a body has (for validation)."""
    counts = {"role": 0, "cache": 0, "output_schema": 0}

    def walk(nodes: list[_Node]) -> None:
        for node in nodes:
            if node.kind in counts:
                counts[node.kind] += 1
            walk(node.body)
            walk(node.else_body)

    walk(parse(template))
    return counts


def validate_body(
    template: str | None,
    declared: dict[str, str],
    *,
    field_name: str = "body",
) -> ValidationResult:
    """Validate a body for syntax and variable usage.

    ``declared`` maps a variable name to its declared type. Detects (errors):
    malformed/unclosed blocks (with line/column), references to undeclared
    variables, and a construct that contradicts the declared type (``{{media x}}``
    on a text variable, ``{{#each x}}`` on a number, ``{{x}}`` on an image).
    Detects (warnings): variables declared but never referenced — unless they
    are media variables, which may be attached by purpose without a token.
    """
    result = ValidationResult()
    try:
        found = detect_variables(template)
    except (TemplateSyntaxError, PartialNotAvailableError) as exc:
        result.valid = False
        line, column = _extract_line_col(exc.message)
        result.errors.append(CompileError(exc.message, line, column, field_name))
        return result

    for name in sorted(found):
        var = found[name]
        declared_type = declared.get(name)
        if declared_type is None:
            result.valid = False
            result.errors.append(
                CompileError(
                    f"Variable '{name}' is referenced but not declared",
                    var.line,
                    var.column,
                    field_name,
                )
            )
            continue
        for usage in sorted(var.usages):
            problem = _usage_problem(usage, declared_type)
            if problem:
                result.valid = False
                result.errors.append(
                    CompileError(
                        f"Variable '{name}' is declared as {declared_type} but {problem}",
                        var.line,
                        var.column,
                        field_name,
                    )
                )
        # ``{{media this}}`` directly under ``{{#each frames}}`` records an empty nested
        # path; that is a media list, not an item shape, so it needs no list type.
        item_paths = {path for path in var.nested if path}
        if item_paths and declared_type not in ("list", "object"):
            result.valid = False
            result.errors.append(
                CompileError(
                    f"Variable '{name}' is declared as {declared_type} but is used with "
                    "a dotted path or loop item, which needs a list or object",
                    var.line,
                    var.column,
                    field_name,
                )
            )
        for nested_path, usages in sorted(var.nested.items()):
            nested_type = declared.get(f"{name}.{nested_path}") if nested_path else None
            if nested_type is None:
                continue
            for usage in sorted(usages):
                problem = _usage_problem(usage, nested_type)
                if problem:
                    result.valid = False
                    result.errors.append(
                        CompileError(
                            f"Variable '{name}.{nested_path}' is declared as {nested_type} "
                            f"but {problem}",
                            var.line,
                            var.column,
                            field_name,
                        )
                    )

    referenced = set(found)
    for name, var in found.items():
        referenced.update(f"{name}.{path}" for path in var.nested if path)
    for name in sorted(set(declared) - referenced):
        if declared[name] in MEDIA_TYPES or declared[name] in LIBRARY_TYPES:
            continue
        result.warnings.append(
            CompileError(f"Variable '{name}' is declared but never referenced", 0, 0, field_name)
        )
    return result


MEDIA_TYPES = frozenset({"image", "video", "audio", "file"})
LIBRARY_TYPES = frozenset({"voice", "character", "style"})
_TEXT_LIKE = frozenset({"text", "number", "boolean", "list", "object"})


def _usage_problem(usage: str, declared_type: str) -> str | None:
    """Why ``usage`` is wrong for ``declared_type``, or ``None`` when it fits."""
    if usage == "media":
        if declared_type in MEDIA_TYPES or declared_type in ("list", "object"):
            return None
        return "placed with {{media}}, which needs a media variable"
    if usage == "voice":
        return (
            None
            if declared_type == "voice"
            else "placed with {{voice}}, which needs a voice variable"
        )
    if usage == "list":
        # A media variable with a count above one is a list of items (``{{#each frames}}``).
        if declared_type in ("list", "object") or declared_type in MEDIA_TYPES:
            return None
        return "iterated with {{#each}}"
    if usage == "condition":
        return None  # any value has a truthiness
    # plain text substitution
    if declared_type in _TEXT_LIKE or declared_type == "messages":
        return None
    return "substituted as text; place it with {{media}} or {{voice}} instead"


def _extract_line_col(message: str) -> tuple[int, int]:
    """Best-effort parse of ``line X, column Y`` from an error message."""
    m = re.search(r"line (\d+), column (\d+)", message)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 0, 0
