"""Regression tests for event source namespace conventions."""

from pathlib import Path


class TestEventNamespace:
    """Ensure no code uses the legacy 'medialake.' event source prefix."""

    def test_no_medialake_event_sources_in_backend(self):
        """Backend source must not contain 'medialake.' event source strings."""
        backend_src = Path(__file__).parent.parent.parent.parent / "backend" / "src"
        violations = []
        for py_file in backend_src.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            if '"medialake.' in content or "'medialake." in content:
                violations.append(str(py_file.relative_to(backend_src)))
        assert not violations, f"Backend files with legacy medialake. event sources: {violations}"

    def test_no_medialake_event_sources_in_infra(self):
        """Infra stacks must not contain 'medialake.' event source strings."""
        infra_stacks = Path(__file__).parent.parent.parent / "stacks"
        violations = []
        for py_file in infra_stacks.glob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            if '"medialake.' in content or "'medialake." in content:
                violations.append(py_file.name)
        assert not violations, f"Stack files with legacy medialake. event sources: {violations}"
