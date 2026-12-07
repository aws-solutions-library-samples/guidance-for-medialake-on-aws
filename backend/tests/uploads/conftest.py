"""Pytest setup for the uploads domain.

The uploads Lambdas import their siblings flat (``from config import ...``) because
the deployed handler's working directory is ``backend/src/uploads``. The root
conftest only puts ``backend/src`` on the path, so that directory is added here.
``config`` also reads required environment variables at import time.
"""

import os
import sys
from pathlib import Path

os.environ.setdefault("S3_BUCKET", "test-upload-bucket")
os.environ.setdefault("ASSET_UPLOADS_TABLE", "test-asset-uploads")
os.environ.setdefault("AWS_REGION", "us-east-1")

_uploads_src = str(Path(__file__).resolve().parents[2] / "src" / "uploads")
if _uploads_src not in sys.path:
    sys.path.insert(0, _uploads_src)
