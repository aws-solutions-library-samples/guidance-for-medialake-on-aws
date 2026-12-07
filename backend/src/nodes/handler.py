"""Root handler shim — re-exports the API handler for Lambda.

Lambda handler path: ``handler.handler``
Code asset root: ``backend/src/nodes``

This avoids the ``api.handler.handler`` dotted handler path which causes
Python to treat ``api/`` as a package and fail with
"attempted relative import beyond top-level package".
"""

from api.handler import handler  # noqa: F401
