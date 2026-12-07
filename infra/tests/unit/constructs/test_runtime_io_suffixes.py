"""The async I/O suffixes every side agrees on, and the Models Service IAM is built from.

``compact_endpoint_map`` and the ``SAGEMAKER_ENDPOINT_MAP`` it rendered were removed in
task 1.6: the transport now reads its I/O prefixes from
the runtime descriptor. What those tests also pinned still matters: the suffixes the
TypeScript transport rebuilds (``ASYNC_IO_SUFFIXES`` in
``backend/src/models/infra/drivers/sagemaker-async.ts``) must be the ones the writer uses —
the ``sagemaker-async`` driver's ``io_paths`` — and the ones the Models Service's S3
grants are derived from (``ModelsServiceConstants.RUNTIME_IO_*``). A suffix that drifted
on one side would leave the transport polling a prefix it may not read.

The ``SageMakerModel`` leg went with the construct: the driver is now the
only writer of an endpoint's async I/O configuration.
"""

from __future__ import annotations

import re
from pathlib import Path

from constants import ModelsServiceConstants

_REPO = Path(__file__).resolve().parents[4]
_EXPECTED = {"async-input", "async-output", "async-failure"}


def _granted() -> set[str]:
    return {
        ModelsServiceConstants.RUNTIME_IO_INPUT_SUFFIX,
        *ModelsServiceConstants.RUNTIME_IO_RESULT_SUFFIXES,
    }


def _transport_suffixes() -> set[str]:
    transport = (_REPO / "backend/src/models/infra/drivers/sagemaker-async.ts").read_text(
        encoding="utf-8"
    )
    block = re.search(r"ASYNC_IO_SUFFIXES = \{(.*?)\}", transport, re.S)
    assert block, "ASYNC_IO_SUFFIXES not found in drivers/sagemaker-async.ts"
    return set(re.findall(r"'(async-[a-z]+)'", block.group(1)))


def _driver_suffixes() -> set[str]:
    names = (_REPO / "backend/src/models/runtime/drivers/sagemaker_async/names.py").read_text(
        encoding="utf-8"
    )
    return set(re.findall(r'f"\{root\}/(async-[a-z]+)"', names))


def test_typescript_rebuilds_the_suffixes_the_runtime_driver_writes() -> None:
    assert _transport_suffixes() == _driver_suffixes() == _EXPECTED


def test_the_models_service_grants_cover_exactly_those_suffixes() -> None:
    assert _granted() == _transport_suffixes() == _EXPECTED


def test_the_audio_io_root_is_the_one_pipeline_nodes_build() -> None:
    """``audio-models/<id>/async-*`` is the path pipeline nodes already build."""
    assert "audio-models" in ModelsServiceConstants.RUNTIME_IO_ROOTS
    assert ModelsServiceConstants.AUDIOSHAKE_IO_PREFIX.startswith("audio-models/")
