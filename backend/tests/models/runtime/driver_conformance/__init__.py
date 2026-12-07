"""Runtime driver conformance suite.

Runs every check in the driver SDK (``tests/models/runtime/driver_sdk``) against every
**installable** registered driver (``experimental`` or ``accepted``, in the production
registry and the test registry), each through its harness here:
``fake_local_harness.py`` over ``FakeCloud``, ``sagemaker_async_harness.py`` over
``SageMakerFakeCloud`` and ``lambda_container_harness.py`` over ``LambdaFakeCloud``. A driver
with no harness yet must carry a reasoned pending entry in ``test_conformance.py`` (none
does today).

``broken_fakes.py`` holds one deliberately broken ``fake-local`` per check, and the suite
proves each check fails against its broken fake, so no check can pass vacuously.
"""
