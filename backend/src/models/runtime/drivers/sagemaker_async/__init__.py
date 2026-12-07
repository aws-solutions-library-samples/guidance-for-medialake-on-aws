"""``sagemaker-async`` control adapter.

The registry names this package's driver as ``.drivers.sagemaker_async:SageMakerAsyncDriver``.
It is the only code in ``backend/src/models`` allowed to call the SageMaker, Application
Auto Scaling and CloudWatch ``Create*``/``Put*``/``Register*`` APIs
(``tests/guardrails/test_runtime_creation_apis_only_in_drivers.py``), and it registers
every resource it creates, before creating it, through
``RuntimeResourceRegistry.register_platform(service="models", ...)``
(``tests/guardrails/test_runtime_resources_are_registered.py``).

Modules: :mod:`.driver` (the :class:`~models.runtime.drivers.base.RuntimeDriver`),
:mod:`.names` (resource names), :mod:`.settings`, :mod:`.clients` (injectable boto3
clients), :mod:`.scaling`, :mod:`.classify`, :mod:`.invocation`, :mod:`.cleanup`,
:mod:`.quota_cost` and :mod:`.results`.
"""

from __future__ import annotations

from .driver import SageMakerAsyncDriver
from .settings import SageMakerAsyncSettings

__all__ = ["SageMakerAsyncDriver", "SageMakerAsyncSettings"]
