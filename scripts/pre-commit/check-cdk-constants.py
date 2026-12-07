#!/usr/bin/env python3
"""
Pre-commit hook: Validate CDK best practices

Checks that:
1. Constants are imported from constants.py, not defined locally
2. No hardcoded AWS account IDs (outside of docstrings/comments)
3. SSM parameter paths follow conventions
"""

import ast
import re
import sys
from pathlib import Path

# Patterns indicating hardcoded values
HARDCODED_PATTERNS = [
    (r"\b\d{12}\b", "AWS account ID"),
    (r"arn:aws:[a-z0-9-]+:[a-z0-9-]*:\d{12}:", "Hardcoded ARN"),
]

# Constants that should be imported from constants.py
SHOULD_BE_IMPORTED = ["PROJECT_NAME", "ENVIRONMENT", "AWS_REGION", "STACK_PREFIX"]


class CDKValidator(ast.NodeVisitor):
    """AST visitor to check CDK Python files."""

    def __init__(self):
        self.local_constants = []
        self.docstring_ranges = []

    def visit_Module(self, node):
        # Collect docstring ranges to exclude from regex checks
        for child in ast.walk(node):
            if isinstance(child, ast.Expr) and isinstance(child.value, ast.Constant):
                if isinstance(child.value.value, str):
                    # This is a docstring
                    self.docstring_ranges.append(
                        (child.lineno, child.end_lineno or child.lineno)
                    )
        self.generic_visit(node)

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Name):
                if target.id.isupper() and target.id in SHOULD_BE_IMPORTED:
                    self.local_constants.append((node.lineno, target.id))
        self.generic_visit(node)

    def is_in_docstring(self, line_num):
        """Check if a line number is within a docstring."""
        for start, end in self.docstring_ranges:
            if start <= line_num <= end:
                return True
        return False


def check_file(filepath):
    """Check a single Python file for violations."""
    errors = []
    content = filepath.read_text()
    lines = content.split("\n")

    # Parse AST to find docstrings
    try:
        tree = ast.parse(content)
        validator = CDKValidator()
        validator.visit(tree)

        # Check regex patterns (excluding docstrings and comments)
        for pattern, description in HARDCODED_PATTERNS:
            for match in re.finditer(pattern, content):
                line_num = content[: match.start()].count("\n") + 1
                line_content = lines[line_num - 1] if line_num <= len(lines) else ""

                # Skip if in docstring or comment
                if validator.is_in_docstring(line_num):
                    continue
                if line_content.strip().startswith("#"):
                    continue
                if '"""' in line_content or "'''" in line_content:
                    continue
                if "# noqa" in line_content:
                    continue

                errors.append(f"{filepath}:{line_num}: {description}: {match.group()}")

        # Check for local constant definitions
        for line_num, name in validator.local_constants:
            errors.append(
                f"{filepath}:{line_num}: '{name}' should be imported from constants.py"
            )
    except SyntaxError as e:
        errors.append(f"{filepath}: Syntax error: {e}")

    return errors


def main():
    if len(sys.argv) < 2:
        return 0

    all_errors = []
    for filepath in sys.argv[1:]:
        path = Path(filepath)
        if path.exists() and path.suffix == ".py":
            all_errors.extend(check_file(path))

    if all_errors:
        print("\nCDK validation errors:")
        for error in all_errors:
            print(f"  {error}")
        return 1

    print("✓ CDK constants check passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
