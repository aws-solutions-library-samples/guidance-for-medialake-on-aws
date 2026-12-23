"""Regression tests for event source namespace conventions."""

import re
from pathlib import Path


class TestEventNamespace:
    """Ensure no code uses the legacy 'medialake.' event source prefix."""

    def test_no_medialake_event_sources_in_backend(self):
        """Backend source must not use 'medialake.' as an event ``source`` value.

        Other ``medialake.`` strings are legitimate (``api_version`` schema ids such as
        ``medialake.models/v1`` and tag keys), so only a ``source`` assignment counts.
        """
        backend_src = Path(__file__).parent.parent.parent.parent / "backend" / "src"
        source_pattern = re.compile(r"""(["']source["']|\b[Ss]ource)\s*[:=]\s*["']medialake\.""")
        violations = []
        for py_file in backend_src.rglob("*.py"):
            content = py_file.read_text(encoding="utf-8")
            if source_pattern.search(content):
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
