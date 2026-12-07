"""`fusion.routingMode` is defined identically in the Config and Search models.

Both models use Lambda-style imports and cannot be imported into one process (see
``test_search_profile_mirror``), so the parity is asserted on the source.
"""

from __future__ import annotations

import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[3] / "src"
MODELS = (SRC / "config/domain/search_profile.py", SRC / "search/domain/profile.py")
PARSERS = (
    SRC / "config/api/routes/search_profiles.py",
    SRC / "config/infra/search_profile_repository.py",
    SRC / "search/infra/profile_store.py",
    SRC / "search/workers/project_search_profiles/handler.py",
)


def _modes(text: str) -> set[str]:
    block = text[text.index("class RoutingMode(StrEnum):") :]
    block = block[: block.index("@dataclass")]
    return set(re.findall(r'= "(\w+)"', block))


def test_both_models_declare_the_same_modes_and_default():
    for path in MODELS:
        text = path.read_text()
        assert _modes(text) == {"off", "replace", "multiply"}, path
        assert "routing_mode: RoutingMode = RoutingMode.REPLACE" in text, path
        assert '"routingMode": self.routing_mode.value' in text, path


def test_every_reader_parses_the_mode():
    for path in PARSERS:
        assert re.search(
            r"routing_mode=_enum\(RoutingMode, \"routing_?[Mm]ode\"", path.read_text()
        ), path
