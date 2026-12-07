"""Segment template compiler — a purpose-built, single-pass parser/renderer.

Implements exactly the documented Handlebars-style subset and nothing more:

    {{slot}}                           simple substitution (dotted paths allowed)
    {{#if slot}}...{{else}}...{{/if}}  conditional (truthiness of ``slot``)
    {{#each arr}}...{{/each}}           iteration, with {{this}} and {{@index}}

This is **not** Jinja2 or any general template engine. Rationale: no
sandbox-escape surface, precise line/column errors for the editor, and strictly
single-pass rendering — substituted slot values are **never** re-parsed as
template syntax (the core template-injection defense). Pure Python, no AWS
imports; property-tested with Hypothesis.

Renders one *segment body* at a time. Assembling rendered segments into the
provider-agnostic intermediate representation is the renderer's job
(``domain/renderer.py``), not the compiler's — the compiler knows nothing about
roles, modalities, or destinations.

"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from domain.errors import (
    ConditionalResolutionError,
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
#   top-level slot multiplies (five levels over a 100-item list is 10^10 passes).
#   A million is ~1 s of rendering and far past any list that fits the 6 MB
#   request a slot value arrives in.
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

_TAG_RE = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_IDENTIFIER_HEAD_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*")


# ---------------------------------------------------------------------------
# Public result types
# ---------------------------------------------------------------------------


@dataclass
class CompileError:
    """A single template error with 1-based line/column position."""

    message: str
    line: int
    column: int
    segment_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "line": self.line,
            "column": self.column,
            "segment_id": self.segment_id,
        }


@dataclass
class ValidationResult:
    """Result of validating a set of components."""

    valid: bool = True
    errors: list[CompileError] = field(default_factory=list)
    warnings: list[CompileError] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "errors": [e.to_dict() for e in self.errors],
            "warnings": [w.to_dict() for w in self.warnings],
        }


# ---------------------------------------------------------------------------
# Tokens / AST
# ---------------------------------------------------------------------------


@dataclass
class _Token:
    kind: str  # text | var | if_open | else | if_close | each_open | each_close | this | index
    value: str
    line: int
    column: int


@dataclass
class _Node:
    kind: str  # text | var | this | index | if | each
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


def _classify_tag(inner: str, line: int, column: int) -> _Token:
    """Classify the content of a ``{{...}}`` tag into a token."""
    if not inner:
        raise TemplateSyntaxError(f"Empty tag at line {line}, column {column}")
    if inner.startswith("#if"):
        cond = inner[3:].strip()
        if not cond:
            raise TemplateSyntaxError(f"'#if' requires a variable at line {line}, column {column}")
        return _Token("if_open", cond, line, column)
    if inner.startswith("#each"):
        expr = inner[5:].strip()
        if not expr:
            raise TemplateSyntaxError(
                f"'#each' requires an array variable at line {line}, column {column}"
            )
        return _Token("each_open", expr, line, column)
    if inner in ("/if", "else", "/each", "this", "@index"):
        kind = {
            "/if": "if_close",
            "else": "else",
            "/each": "each_close",
            "this": "this",
            "@index": "index",
        }[inner]
        return _Token(kind, inner, line, column)
    if inner.startswith("this."):
        return _Token("this", inner, line, column)
    if inner.startswith(("#", "/")):
        raise TemplateSyntaxError(
            f"Unknown block tag '{{{{{inner}}}}}' at line {line}, column {column}"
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
            if tok.kind == "text":
                nodes.append(_Node("text", tok.value, tok.line, tok.column))
            elif tok.kind == "var":
                nodes.append(_Node("var", tok.value, tok.line, tok.column))
            elif tok.kind == "this":
                nodes.append(_Node("this", tok.value, tok.line, tok.column))
            elif tok.kind == "index":
                nodes.append(_Node("index", tok.value, tok.line, tok.column))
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


# ---------------------------------------------------------------------------
# Rendering (single pass — substituted values are never re-parsed)
# ---------------------------------------------------------------------------


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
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

    One budget is shared by every segment of a render (``renderer.render`` creates it),
    so the bounds cover the prompt as a whole — a hundred segments each just under a
    per-segment cap would otherwise add up to a response no transport can carry.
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

    def emit(self, text: str, out: list[str]) -> None:
        """Append ``text`` to ``out``, charging its serialized size."""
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
        out.append(text)

    def iterate(self, count: int, name: str) -> None:
        """Charge ``count`` ``#each`` iterations over ``name`` before running them."""
        self.iterations += count
        if self.iterations > self.max_iterations:
            raise RenderedOutputTooLargeError(
                f"'#each {name}' takes the render past the maximum of "
                f"{self.max_iterations} iterations"
            )


def _render_nodes(
    nodes: list[_Node],
    variables: dict[str, Any],
    this_value: Any,
    index: int | None,
    out: list[str],
    budget: RenderBudget,
) -> None:
    for node in nodes:
        if node.kind == "text":
            budget.emit(node.value, out)
        elif node.kind == "var" or node.kind == "this":
            budget.emit(_stringify(_resolve_path(node.value, variables, this_value)), out)
        elif node.kind == "index":
            budget.emit("" if index is None else str(index), out)
        elif node.kind == "if":
            cond = _resolve_path(node.value, variables, this_value)
            branch = node.body if _truthy(cond) else node.else_body
            _render_nodes(branch, variables, this_value, index, out, budget)
        elif node.kind == "each":
            seq = _resolve_path(node.value, variables, this_value)
            if not isinstance(seq, list):
                continue
            budget.iterate(len(seq), node.value)
            for i, item in enumerate(seq):
                _render_nodes(node.body, variables, item, i, out, budget)


def render_segment_body(
    template: str | None,
    values: dict[str, Any],
    budget: RenderBudget | None = None,
) -> str:
    """Compile and render a single segment body against slot ``values``.

    Single-pass: slot values are emitted as plain text and never re-parsed.
    Raises :class:`TemplateSyntaxError` (PROMPTS-006) on malformed syntax and
    :class:`RenderedOutputTooLargeError` (PROMPTS-016) when the render exceeds
    ``budget`` — a fresh one when none is given, a shared one when the caller is
    rendering a whole prompt.
    """
    if not template:
        return ""
    nodes = _Parser(_tokenize(template)).parse()
    out: list[str] = []
    _render_nodes(nodes, values, None, None, out, budget or RenderBudget())
    return "".join(out)


def evaluate_conditional(expression: str | None, values: dict[str, Any]) -> bool:
    """Evaluate a segment's ``conditional`` against slot ``values``.

    The expression grammar is deliberately tiny — a slot path, optionally negated
    with ``!``, optionally compared to a literal with ``==`` / ``!=``. There is no
    arbitrary expression evaluation here: a prompt author must not be able to run
    code inside a conditional, and a richer grammar would need a sandbox.

    An absent conditional means "always include".
    """
    if expression is None or not expression.strip():
        return True

    expr = expression.strip()
    for operator in ("==", "!="):
        if operator in expr:
            left_raw, right_raw = expr.split(operator, 1)
            left = _navigate(values, left_raw.strip())
            right = _parse_literal(right_raw.strip())
            return (left == right) if operator == "==" else (left != right)

    negate = expr.startswith("!")
    path = expr[1:].strip() if negate else expr
    if not path:
        raise ConditionalResolutionError(f"Malformed conditional '{expression}'")
    truth = _truthy(_navigate(values, path))
    return (not truth) if negate else truth


def _parse_literal(raw: str) -> Any:
    """Parse a conditional right-hand side literal."""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    lowered = raw.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    if lowered in ("null", "none"):
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        return raw


def estimate_tokens(text: str) -> int:
    """Heuristic token estimate (``ceil(chars / 4)``) — not a real tokenizer."""
    return -(-len(text) // 4)


# ---------------------------------------------------------------------------
# Validation (collects errors/warnings — used by draft save / validate / publish)
# ---------------------------------------------------------------------------


def _collect_referenced_names(nodes: list[_Node], names: set[str]) -> None:
    """Collect top-level variable identifiers referenced by the AST."""
    for node in nodes:
        if node.kind in ("var", "if", "each") and node.value:
            head = _IDENTIFIER_HEAD_RE.match(node.value)
            # ``this``-scoped references are not top-level variables
            if head and not node.value.startswith("this"):
                names.add(head.group(0))
        _collect_referenced_names(node.body, names)
        _collect_referenced_names(node.else_body, names)


def validate_segment_bodies(
    bodies: dict[str, str | None],
    slot_names: set[str],
) -> ValidationResult:
    """Validate segment bodies for syntax and slot usage.

    ``bodies`` maps a label (the segment id) to its template body, so an error
    points at the segment the author must fix.

    Detects (errors): malformed/unclosed blocks (with line/column), and
    references to undefined slots. Detects (warnings): slots declared but never
    referenced by any segment.
    """
    result = ValidationResult()
    referenced: set[str] = set()

    for label, template in bodies.items():
        if not template:
            continue
        try:
            nodes = _Parser(_tokenize(template)).parse()
        except TemplateSyntaxError as exc:
            result.valid = False
            line, column = _extract_line_col(exc.message)
            result.errors.append(CompileError(f"[{label}] {exc.message}", line, column, label))
            continue
        _collect_referenced_names(nodes, referenced)

    undefined = referenced - slot_names
    for name in sorted(undefined):
        result.valid = False
        result.errors.append(CompileError(f"Slot '{name}' is referenced but not declared", 0, 0))

    unused = slot_names - referenced
    for name in sorted(unused):
        result.warnings.append(
            CompileError(f"Slot '{name}' is declared but never referenced", 0, 0)
        )

    return result


def _extract_line_col(message: str) -> tuple[int, int]:
    """Best-effort parse of ``line X, column Y`` from an error message."""
    m = re.search(r"line (\d+), column (\d+)", message)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 0, 0
