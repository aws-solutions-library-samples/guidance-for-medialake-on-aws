"""The shared copying-worker core is provider-neutral: no provider's name appears in it."""

from __future__ import annotations

import re
from pathlib import Path

import shared_utilities.copy_worker as core

_PROVIDERS = re.compile(r"\b(box|gcs|google|azure|blob)\b", re.IGNORECASE)


def test_no_module_of_the_core_names_a_provider():
    package = Path(core.__file__).parent
    offenders = {}
    for path in sorted(package.glob("*.py")):
        hits = sorted(set(_PROVIDERS.findall(path.read_text(encoding="utf-8"))))
        if hits:
            offenders[path.name] = hits
    assert offenders == {}


def test_the_scan_sees_a_provider_name():
    assert _PROVIDERS.search("the Google bucket")
    assert not _PROVIDERS.search("an object store")
