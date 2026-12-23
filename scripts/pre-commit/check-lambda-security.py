#!/usr/bin/env python3
"""
Pre-commit hook: Validate Lambda function security patterns.

Checks for:
1. SQL injection patterns (dynamic SQL execution)
2. Unsafe subprocess calls with string concatenation
3. eval() and exec() usage
4. Hardcoded secrets in variable assignments

A constant that only NAMES something (UPPER_CASE ending in _ENV, _HEADER, _PATTERN,
_FIELD, _VARIABLE or _NAME) is not checked. Any other false positive takes a line comment
``# lambda-security: not-a-secret (<reason>)``.

Exit codes:
- 0: All checks passed
- 1: Security violations found
"""

import ast
import sys
from pathlib import Path
from typing import NamedTuple


class Violation(NamedTuple):
    """Security violation found in code."""

    filepath: str
    line: int
    message: str


class LambdaSecurityVisitor(ast.NodeVisitor):
    """AST visitor to check Lambda handlers for security anti-patterns."""

    # Keywords that suggest a variable contains sensitive data
    SECRET_KEYWORDS = frozenset(
        [
            "password",
            "secret",
            "api_key",
            "apikey",
            "token",
            "credential",
            "private_key",
        ]
    )

    # Dangerous SQL execution methods
    SQL_EXECUTE_METHODS = frozenset(["execute", "executemany", "executescript"])

    # Dangerous subprocess methods
    SUBPROCESS_METHODS = frozenset(
        ["check_output", "run", "call", "Popen", "check_call"]
    )

    # Base classes that indicate enum definitions (assignments are enum members, not secrets)
    ENUM_BASE_CLASSES = frozenset(["Enum", "StrEnum", "IntEnum", "Flag", "IntFlag"])

    # Constant-name suffixes that say the value NAMES or DESCRIBES something rather than
    # being it: an environment variable (``HMAC_SECRET_ARN_ENV = "API_KEY_HMAC_SECRET_ARN"``),
    # an HTTP header, a regex, a record field, a template variable, a resource name. A
    # secret literal is never called one of these. Applies to UPPER_CASE constants only, so
    # ``password_env = "hunter2"`` in a local variable is still checked.
    NAME_ONLY_SUFFIXES = ("_ENV", "_HEADER", "_PATTERN", "_FIELD", "_VARIABLE", "_NAME")

    # Per-line allow marker for a constant whose name contains a secret keyword but whose
    # value is a key, identifier or regex (a DynamoDB key, a JSON key, a token grammar).
    # Put the reason after the marker so a reviewer can judge it.
    ALLOW_MARKER = "lambda-security: not-a-secret"

    def __init__(self, filepath: str, source_lines: list[str] | None = None) -> None:
        self.filepath = filepath
        self.violations: list[Violation] = []
        self._in_enum_class = False
        self._source_lines = source_lines or []

    def _is_name_only_constant(self, name: str) -> bool:
        return name.isupper() and name.endswith(self.NAME_ONLY_SUFFIXES)

    def _has_allow_marker(self, node: ast.stmt) -> bool:
        end = getattr(node, "end_lineno", None) or node.lineno
        return any(
            self.ALLOW_MARKER in self._source_lines[i - 1]
            for i in range(node.lineno, end + 1)
            if 0 < i <= len(self._source_lines)
        )

    def _add_violation(self, line: int, message: str) -> None:
        self.violations.append(Violation(self.filepath, line, message))

    def _is_dynamic_string(self, node: ast.expr) -> bool:
        """Check if a node represents a dynamically constructed string."""
        # String concatenation with +
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return True
        # f-string
        if isinstance(node, ast.JoinedStr):
            return True
        # % formatting
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return True
        # .format() call
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "format":
                return True
        return False

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Track Enum class definitions to skip enum member assignments."""
        is_enum = any(
            (isinstance(base, ast.Name) and base.id in self.ENUM_BASE_CLASSES)
            or (isinstance(base, ast.Attribute) and base.attr in self.ENUM_BASE_CLASSES)
            for base in node.bases
        )
        if is_enum:
            prev = self._in_enum_class
            self._in_enum_class = True
            self.generic_visit(node)
            self._in_enum_class = prev
        else:
            self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        """Check function calls for security issues."""
        # Check for eval/exec usage
        if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
            self._add_violation(
                node.lineno,
                f"Dangerous {node.func.id}() usage - avoid dynamic code execution",
            )

        # Check for SQL injection patterns
        if isinstance(node.func, ast.Attribute):
            if node.func.attr in self.SQL_EXECUTE_METHODS:
                for arg in node.args:
                    if self._is_dynamic_string(arg):
                        self._add_violation(
                            node.lineno,
                            "Dynamic SQL execution detected - use parameterized queries instead",
                        )
                        break

            # Check for unsafe subprocess calls
            if node.func.attr in self.SUBPROCESS_METHODS:
                for arg in node.args:
                    if self._is_dynamic_string(arg):
                        self._add_violation(
                            node.lineno,
                            "Unsafe subprocess call with dynamic string - use list arguments",
                        )
                        break

        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        """Check variable assignments for hardcoded secrets."""
        # Enum member assignments are not secrets
        if self._in_enum_class:
            self.generic_visit(node)
            return

        for target in node.targets:
            if isinstance(target, ast.Name):
                name_lower = target.id.lower()
                # Check if variable name suggests it's a secret
                if self._is_name_only_constant(target.id) or self._has_allow_marker(node):
                    continue
                if any(kw in name_lower for kw in self.SECRET_KEYWORDS):
                    # Check if value is a non-empty string literal
                    if isinstance(node.value, ast.Constant) and isinstance(
                        node.value.value, str
                    ):
                        value = node.value.value
                        # Skip empty strings, placeholders, and env var references
                        if (
                            value
                            and not value.startswith("${")
                            and not value.startswith("$")
                            and value not in ("", "PLACEHOLDER", "CHANGE_ME", "xxx")
                        ):
                            self._add_violation(
                                node.lineno,
                                f"Potential hardcoded secret in '{target.id}' - use environment variables or Secrets Manager",
                            )

        self.generic_visit(node)


def check_file(filepath: Path) -> list[Violation]:
    """Check a single Python file for security violations."""
    try:
        content = filepath.read_text(encoding="utf-8")
        tree = ast.parse(content)
        visitor = LambdaSecurityVisitor(str(filepath), content.splitlines())
        visitor.visit(tree)
        return visitor.violations
    except SyntaxError as e:
        return [Violation(str(filepath), e.lineno or 0, f"Syntax error: {e.msg}")]
    except Exception as e:
        return [Violation(str(filepath), 0, f"Error parsing file: {e}")]


def main() -> int:
    """Main entry point."""
    if len(sys.argv) < 2:
        return 0

    all_violations: list[Violation] = []

    for filepath_str in sys.argv[1:]:
        filepath = Path(filepath_str)
        if filepath.exists() and filepath.suffix == ".py":
            all_violations.extend(check_file(filepath))

    if all_violations:
        print("\n🔒 Lambda Security Violations:")
        for v in all_violations:
            print(f"  {v.filepath}:{v.line}: {v.message}")
        print()
        return 1

    print("✓ Lambda security check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
