"""``lambda-container`` control adapter.

The registry names this package's driver as
``.drivers.lambda_container:LambdaContainerDriver``. With ``sagemaker_async`` it is the
only code in ``backend/src/models`` allowed to call the Lambda ``CreateFunction`` /
``CreateAlias`` APIs (``tests/guardrails/test_runtime_creation_apis_only_in_drivers.py``),
and it registers the function and its log group before creating them.

Modules: :mod:`.driver`, :mod:`.names`, :mod:`.settings`, :mod:`.clients` (injectable
clients and the throttle retry), :mod:`.invocation`, :mod:`.cleanup`,
:mod:`.quota_cost` and :mod:`.results`.
"""

from __future__ import annotations

from .driver import LambdaContainerDriver
from .settings import LambdaContainerSettings

__all__ = ["LambdaContainerDriver", "LambdaContainerSettings"]
