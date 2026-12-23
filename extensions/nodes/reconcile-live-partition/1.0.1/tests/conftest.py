"""Put the node ``src/`` and the real ``node-middleware-python`` layer on ``sys.path``."""

import os
import sys

_ROOT = os.path.dirname(__file__)
_SRC = os.path.abspath(os.path.join(_ROOT, "..", "src"))
_LAYER = os.path.abspath(
    os.path.join(_ROOT, "..", "..", "..", "..", "..", "layers", "node-middleware-python", "python")
)

for _p in (_LAYER, _SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# Every link the node builds is checked, as it is built, against the relationship types the
# platform ships: the Entity Service refuses a metadata key the type does not declare, so a
# builder that emitted one would fail at run time. Wrapping the one constructor each module
# routes its links through makes every scenario test in this suite a check of that.
_TESTS = os.path.abspath(os.path.join(_ROOT, "..", "..", "..", "tests"))
if _TESTS not in sys.path:
    sys.path.insert(0, _TESTS)

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _links_carry_only_legal_keys(monkeypatch):
    import live
    import stories
    from _link_contract import illegal_keys

    def checked(module):
        build = module._link

        def link(rel, source, target, meta):
            built = build(rel, source, target, meta)
            illegal = illegal_keys(rel, built["metadata"])
            assert not illegal, f"{module.__name__} builds a '{rel}' link with {illegal}"
            return built

        monkeypatch.setattr(module, "_link", link)

    checked(live)
    checked(stories)
