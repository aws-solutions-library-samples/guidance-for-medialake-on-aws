"""Fixtures for the ``deploy_model`` worker tests; the helpers live in :mod:`.support`."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from models.runtime.infra.runtime_table import RuntimeTable

from ..driver_conformance.sagemaker_async_harness import SageMakerAsyncHarness
from ..sagemaker_fake_cloud import SageMakerFakeCloud
from .support import World, make_world
from .support import moto_table as _moto_table

moto_table = _moto_table


@pytest.fixture()
def world(moto_table: RuntimeTable) -> Iterator[World]:
    yield make_world(moto_table)


@pytest.fixture()
def sm_cloud() -> SageMakerFakeCloud:
    return SageMakerAsyncHarness().new_cloud()


@pytest.fixture()
def sm(moto_table: RuntimeTable, sm_cloud: SageMakerFakeCloud) -> Iterator[World]:
    yield make_world(moto_table, sagemaker=True, cloud=sm_cloud)
