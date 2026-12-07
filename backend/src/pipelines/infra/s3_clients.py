"""S3 client construction for routes that hand presigned URLs to a browser.

Every object under the pipeline data bucket is SSE-KMS encrypted, and S3
rejects a KMS-encrypted GET signed with anything older than SigV4:

    400 InvalidArgument — "Requests specifying Server Side Encryption with
    AWS KMS managed keys require AWS Signature Version 4."

A bare ``boto3.client("s3")`` presigns with **SigV2** (query params
``AWSAccessKeyId``/``Signature``). Any such URL 400s the moment the browser
follows it, so media artifacts silently fail to render while the API itself
looks healthy — the response carries a URL, it just cannot be fetched.

The load-bearing knob is ``signature_version="s3v4"`` on the ``Config``, and
it must be set **explicitly**. Two traps make this easy to get wrong:

* ``client.meta.config.signature_version`` reads ``"s3v4"`` even on a bare
  client that presigns SigV2. botocore distinguishes an *explicitly
  configured* signature version from a *resolved default*, and only the
  former makes the presigner emit SigV4. Never assert on that attribute to
  prove a URL is safe — assert on the generated URL's query string
  (``X-Amz-Algorithm=AWS4-HMAC-SHA256`` present, ``AWSAccessKeyId`` absent).
* Passing ``region_name`` alone does **not** fix it. Verified matrix in
  ``us-east-1``: bare → SigV2; ``region_name`` only → SigV2;
  ``Config(signature_version="s3v4")`` → SigV4.

``region_name`` and virtual addressing are still pinned so the URL stays on
the intended regional, virtual-hosted form rather than inheriting whatever
the ambient environment resolves to.

Use this factory for any presigning client rather than constructing one
inline, so the signature version cannot silently regress per route.
"""

from __future__ import annotations

import os

import boto3
from botocore.config import Config


def resolve_region() -> str:
    """Region for the presigning client, from the Lambda runtime environment."""
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")


def build_presigning_s3_client():
    """An S3 client whose presigned URLs work against SSE-KMS objects."""
    return boto3.client(
        "s3",
        region_name=resolve_region(),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
        ),
    )
