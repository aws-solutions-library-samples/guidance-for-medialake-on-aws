"""Regression tests for Lambda handler naming conventions in CDK stacks."""

from pathlib import Path


class TestHandlerConvention:
    """Ensure stacks never reference legacy handler entry points."""

    def test_no_main_handler_in_stacks(self):
        """No stack file should use 'main.handler' or 'main.lambda_handler'."""
        stacks_dir = Path(__file__).parent.parent.parent / "stacks"
        violations = []
        for py_file in stacks_dir.glob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            if "main.handler" in content or "main.lambda_handler" in content:
                violations.append(py_file.name)
        assert not violations, f"Stack files with legacy main.handler references: {violations}"
