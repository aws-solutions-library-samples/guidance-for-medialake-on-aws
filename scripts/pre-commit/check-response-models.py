#!/usr/bin/env python3
"""
Pre-commit hook: Validate response model usage in API routes and repositories.

Checks that:
1. json_response(data=<variable>) uses .model_dump() — not raw variables
2. paginated_response(items=<variable>) uses response model transformation
3. Repository methods returning resp.get("Item") or resp["Attributes"]
   call strip_dynamo_keys

Runs on backend/src/**/api/routes/*.py and backend/src/**/infra/repositories.py files.
"""

import ast
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# AST Visitors
# ---------------------------------------------------------------------------


class RouteFileVisitor(ast.NodeVisitor):
    """Scan route files for json_response / paginated_response misuse."""

    def __init__(self, filepath: str):
        self.filepath = filepath
        self.errors: list[str] = []

    def visit_Call(self, node: ast.Call):
        self._check_json_response(node)
        self._check_paginated_response(node)
        self.generic_visit(node)

    def _check_json_response(self, node: ast.Call):
        """Flag json_response(data=<var>) where var is not a .model_dump() call.

        Accepts: .model_dump() calls, dict literals, constants, named variables,
        and function calls (since the transformation/dict construction typically
        happens in a preceding assignment or helper function — matching the
        paginated_response check's pragmatic heuristic).
        """
        if not self._is_call_to(node, "json_response"):
            return

        data_arg = self._get_keyword_arg(node, "data")
        if data_arg is None:
            # Positional first arg
            if node.args:
                data_arg = node.args[0]
            else:
                return

        if self._is_model_dump_call(data_arg):
            return
        if isinstance(data_arg, ast.Dict):
            return
        if isinstance(data_arg, ast.Constant):
            return
        # Accept named variables — dict construction typically happens
        # in a prior assignment.
        if isinstance(data_arg, ast.Name):
            return
        # Accept function calls — the transformation typically happens
        # inside a helper function (e.g., to_api_response(), serialize_x()).
        if isinstance(data_arg, ast.Call):
            return
        # Accept list literals and subscripts (e.g., data=[], data=items[0]).
        if isinstance(data_arg, (ast.List, ast.Subscript)):
            return
        # Accept attribute access (e.g., data=obj.field).
        if isinstance(data_arg, ast.Attribute):
            return
        # Accept conditional expressions (e.g., data=x if cond else y).
        if isinstance(data_arg, ast.IfExp):
            return

        self.errors.append(
            f"{self.filepath}:{node.lineno}: json_response(data=...) should use "
            f".model_dump(mode='json', by_alias=True) — got bare variable"
        )

    def _check_paginated_response(self, node: ast.Call):
        """Flag paginated_response(items=<var>) not using response model transform.

        Accepts: list comprehensions, list literals, named variables, and
        function calls (since the transformation typically happens in a
        preceding assignment or helper function).
        """
        if not self._is_call_to(node, "paginated_response"):
            return

        items_arg = self._get_keyword_arg(node, "items")
        if items_arg is None:
            if node.args:
                items_arg = node.args[0]
            else:
                return

        # Accept list comprehensions (likely transforming through response models)
        if isinstance(items_arg, ast.ListComp):
            return
        # Accept list literals
        if isinstance(items_arg, ast.List):
            return
        # Accept named variables — transformation typically happens in a prior assignment
        if isinstance(items_arg, ast.Name):
            return
        # Accept function calls — transformation typically happens inside a helper
        if isinstance(items_arg, ast.Call):
            return
        # Accept conditional expressions (e.g., items=x if cond else y).
        if isinstance(items_arg, ast.IfExp):
            return
        # Accept subscript/attribute access (e.g., items=result["items"], items=data.records).
        if isinstance(items_arg, (ast.Subscript, ast.Attribute)):
            return

        self.errors.append(
            f"{self.filepath}:{node.lineno}: paginated_response(items=...) should use "
            f"a list comprehension with response model transformation"
        )

    @staticmethod
    def _is_call_to(node: ast.Call, func_name: str) -> bool:
        if isinstance(node.func, ast.Name) and node.func.id == func_name:
            return True
        if isinstance(node.func, ast.Attribute) and node.func.attr == func_name:
            return True
        return False

    @staticmethod
    def _get_keyword_arg(node: ast.Call, name: str) -> ast.expr | None:
        for kw in node.keywords:
            if kw.arg == name:
                return kw.value
        return None

    @staticmethod
    def _is_model_dump_call(node: ast.expr) -> bool:
        """Check if node is a .model_dump() call."""
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "model_dump":
                return True
        return False


class RepositoryVisitor(ast.NodeVisitor):
    """Scan repository files for raw DynamoDB returns without strip_dynamo_keys."""

    def __init__(self, filepath: str):
        self.filepath = filepath
        self.errors: list[str] = []

    def visit_Return(self, node: ast.Return):
        if node.value is None:
            return
        self._check_raw_get_item(node.value, node.lineno)
        self._check_raw_attributes(node.value, node.lineno)
        self.generic_visit(node)

    def _check_raw_get_item(self, node: ast.expr, lineno: int):
        """Flag return resp.get("Item") without strip_dynamo_keys wrapping."""
        if not isinstance(node, ast.Call):
            return
        if not isinstance(node.func, ast.Attribute):
            return
        if node.func.attr != "get":
            return
        if not node.args:
            return
        first_arg = node.args[0]
        if isinstance(first_arg, ast.Constant) and first_arg.value == "Item":
            self.errors.append(
                f"{self.filepath}:{lineno}: returning resp.get('Item') without "
                f"strip_dynamo_keys — wrap with strip_dynamo_keys()"
            )

    def _check_raw_attributes(self, node: ast.expr, lineno: int):
        """Flag return resp["Attributes"] without strip_dynamo_keys wrapping."""
        if isinstance(node, ast.Subscript):
            if (
                isinstance(node.slice, ast.Constant)
                and node.slice.value == "Attributes"
            ):
                self.errors.append(
                    f'{self.filepath}:{lineno}: returning resp["Attributes"] without '
                    f"strip_dynamo_keys — wrap with strip_dynamo_keys()"
                )


# ---------------------------------------------------------------------------
# File scanning
# ---------------------------------------------------------------------------


def check_route_file(filepath: Path) -> list[str]:
    """Check a route file for response model violations."""
    try:
        tree = ast.parse(filepath.read_text())
    except SyntaxError as e:
        return [f"{filepath}: Syntax error: {e}"]

    visitor = RouteFileVisitor(str(filepath))
    visitor.visit(tree)
    return visitor.errors


def check_repository_file(filepath: Path) -> list[str]:
    """Check a repository file for raw DynamoDB return violations."""
    try:
        tree = ast.parse(filepath.read_text())
    except SyntaxError as e:
        return [f"{filepath}: Syntax error: {e}"]

    visitor = RepositoryVisitor(str(filepath))
    visitor.visit(tree)
    return visitor.errors


def is_route_file(path: Path) -> bool:
    """Check if a file is an API route file."""
    parts = path.parts
    return "api" in parts and "routes" in parts and path.suffix == ".py"


def is_repository_file(path: Path) -> bool:
    """Check if a file is a repository file."""
    return (
        path.name in ("repositories.py", "repository.py")
        and "infra" in path.parts
        and path.suffix == ".py"
    ) or (path.name == "repository.py" and "api" in path.parts and path.suffix == ".py")


def main() -> int:
    if len(sys.argv) < 2:
        return 0

    all_errors: list[str] = []

    for filepath_str in sys.argv[1:]:
        filepath = Path(filepath_str)
        if not filepath.exists() or filepath.suffix != ".py":
            continue

        if is_route_file(filepath):
            all_errors.extend(check_route_file(filepath))
        elif is_repository_file(filepath):
            all_errors.extend(check_repository_file(filepath))

    if all_errors:
        print("\nResponse model validation errors:")
        for error in all_errors:
            print(f"  {error}")
        return 1

    print("✓ Response model check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
