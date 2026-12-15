"""Every producer that still publishes to the CLASSIC bus is declared.

``shared_utilities.event_routing.CLASSIC_PRODUCERS`` decides which consumers may
move to EventsV2. An undeclared classic producer would let a consumer move, after
which it silently stops receiving that producer's events (the bridge forwards V2
to classic only). This scans the code that cannot use the shared V2 publisher:
published extension versions (immutable) and the node middlewares.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from shared_utilities.event_routing import may_match_classic_produced

ROOT = Path(__file__).resolve().parents[3]
EXT = ROOT / "extensions"
_RAW_PUBLISH = re.compile(r"put_events|PutEventsCommand|putEvents")
_SOURCE = re.compile(r"media-lake\.[a-z-]+")
_SUFFIXES = {".py", ".ts", ".js", ".mjs", ".rs", ".java"}


def _sources(path: Path) -> set[str]:
    return set(_SOURCE.findall(path.read_text(errors="ignore")))


#: Installed dependencies and build output, not this repository's publishers. A local
#: node build leaves ``src/node_modules`` (gitignored) holding the AWS SDK's own
#: EventBridge client, and even a directory named ``mediainfo.js``.
_NOT_SOURCE = frozenset({"node_modules", ".venv", "dist", "build", "target", "__pycache__"})


def _raw_publishers() -> list[Path]:
    return [
        p
        for p in EXT.rglob("*")
        if p.suffix in _SUFFIXES
        and p.is_file()
        and _NOT_SOURCE.isdisjoint(p.relative_to(EXT).parts)
        and "test" not in p.name
        and "/tests/" not in str(p)
        and _RAW_PUBLISH.search(p.read_text(errors="ignore"))
    ]


def test_the_scan_finds_raw_publishers():
    assert len(_raw_publishers()) >= 3


_V2_PATH = re.compile(r"EVENT_BUS_ARN")
_V2_CLIENT = re.compile(r"eventbridgev2|EventBridgeV2Client")


def _publishes_v2(path: Path) -> bool:
    """The publisher switches to EventsV2 when ``EVENT_BUS_ARN`` names a V2 bus."""
    text = path.read_text(errors="ignore")
    return bool(_V2_PATH.search(text) and _V2_CLIENT.search(text))


@pytest.mark.parametrize("path", _raw_publishers(), ids=lambda p: str(p.relative_to(EXT)))
def test_every_extension_publisher_reaches_v2_or_is_declared_classic(path):
    """An extension that calls put_events itself must publish to EventsV2 when
    ``EVENT_BUS_ARN`` is set. One that only knows EVENT_BUS_NAME publishes classic with
    any detail type it likes, so its whole source must then be declared classic."""
    if _publishes_v2(path):
        return
    for source in _sources(path):
        probe = {"source": [source], "detail-type": ["AnyTypeAnExtensionMightPublish"]}
        assert may_match_classic_produced(probe), (
            f"{path.relative_to(ROOT)} publishes classic under {source!r}, which "
            "event_routing.CLASSIC_PRODUCERS does not declare"
        )


def test_every_extension_raw_publisher_has_a_v2_path():
    """All of today's raw publishers were given one (connectors s3, fan-out-events,
    source-media-info); a new one without it would be a silent classic producer."""
    missing = [str(p.relative_to(EXT)) for p in _raw_publishers() if not _publishes_v2(p)]
    assert not missing, missing


def test_node_functions_are_given_the_v2_bus():
    """Node middleware publishes to V2 only if the deploy worker injects EVENT_BUS_ARN."""
    src = (ROOT / "backend/src/pipelines/workers/deploy_pipeline/handler.py").read_text()
    body = src[src.index("def _node_service_env") :].split("\ndef ", 1)[0]
    assert '"EVENT_BUS_ARN": EVENT_BUS_ARN' in body


def test_connector_functions_are_given_the_v2_bus():
    # The queue-shape worker's environment is built by its provisioning plan step.
    src = (ROOT / "backend/src/connectors/infra/connector_plans.py").read_text()
    assert '"EVENT_BUS_ARN": v2_bus_arn()' in src
