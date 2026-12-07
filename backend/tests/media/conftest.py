"""Shared test fixtures for Media Service tests.

Mirrors the Lambda runtime layout: the media **domain** ships in the
``domain-media`` layer at ``/opt/python/domain`` and the API code root is
``backend/src/media/api``. So media source uses bare imports — ``from domain.X``
and (in routes) ``from handler import app`` / ``from routes import ...``. These
fixtures put the matching roots on ``sys.path`` so those imports resolve in
tests exactly as they do in Lambda.

Backend domain suites are run **one domain per pytest invocation** (every domain
reuses the bare ``domain`` / ``handler`` / ``routes`` top-level names), so the
``sys.path`` inserts below are scoped to a media-only run.

"""

import os
import sys

# media domain root → bare ``domain.*`` imports resolve (Lambda: /opt/python).
_MEDIA_ROOT = os.path.normpath(os.path.join(os.path.dirname(__file__), "..", "..", "src", "media"))
if _MEDIA_ROOT not in sys.path:
    sys.path.insert(0, _MEDIA_ROOT)

# media API root → ``from handler import app`` / ``from routes import ...`` resolve.
_MEDIA_API_ROOT = os.path.join(_MEDIA_ROOT, "api")
if _MEDIA_API_ROOT not in sys.path:
    sys.path.insert(0, _MEDIA_API_ROOT)

# Default env vars the access-session route reads when its module loads.
os.environ.setdefault("MEDIA_CLOUDFRONT_DOMAIN", "media.test.invalid")
os.environ.setdefault("MEDIA_SIGNING_KEY_PAIR_ID", "TESTKEYPAIRID")
os.environ.setdefault(
    "MEDIA_SIGNING_KEY_SECRET_ARN",
    "arn:aws:secretsmanager:us-east-1:123456789012:secret:test",
)
os.environ.setdefault("POWERTOOLS_SERVICE_NAME", "media")
os.environ.setdefault("POWERTOOLS_METRICS_NAMESPACE", "media")
