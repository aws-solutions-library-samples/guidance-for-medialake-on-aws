"""CloudFormation Custom Resource: browser-upload CORS on the managed intake bucket.

The intake bucket is created by DataPlaneStack, long before the UI's CloudFront
distribution exists, so the bucket construct cannot know the app origin and the
design requirement — CORS "locked to known app origins (no ``*``)"
 — could not be met from there. The interim was
``*``. This resource lives in the UI stack, which knows the distribution domain
(and the custom domain, when configured), and writes the rule after both exist.

The rule is the whole CORS configuration of this bucket: the bucket is ours, no
other writer declares CORS on it (the DataPlane construct no longer does), so
Create/Update replace the configuration and Delete removes it.

Properties:
    BucketName: the intake bucket.
    AllowedOrigins: list of ``https://`` origins (never ``*``).
"""

import json
import logging

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

s3 = boto3.client("s3")

#: Methods a browser upload needs: the presigned PUT itself and the HEAD the
#: upload client issues to verify what landed.
ALLOWED_METHODS = ["PUT", "HEAD"]
#: Multipart completion reads part ETags; without ExposeHeaders the browser
#: cannot see them.
EXPOSE_HEADERS = ["ETag"]
MAX_AGE_SECONDS = 3000


def _origins(props: dict) -> list[str]:
    raw = props.get("AllowedOrigins") or []
    if isinstance(raw, str):
        raw = raw.split(",")
    origins = sorted({o.strip() for o in raw if o and o.strip()})
    if not origins:
        raise ValueError("AllowedOrigins must name at least one origin")
    bad = [o for o in origins if o == "*" or not o.startswith("https://")]
    if bad:
        raise ValueError(f"AllowedOrigins must be https:// app origins, not {bad}")
    return origins


def cors_rule(origins: list[str]) -> dict:
    """The single rule this resource owns."""
    return {
        "ID": "medialake-browser-upload",
        "AllowedMethods": ALLOWED_METHODS,
        "AllowedOrigins": origins,
        "AllowedHeaders": ["*"],
        "ExposeHeaders": EXPOSE_HEADERS,
        "MaxAgeSeconds": MAX_AGE_SECONDS,
    }


def handler(event, context):  # noqa: ARG001
    """Lambda entry point — called by the CDK Provider framework."""
    request_type = event.get("RequestType", "")
    props = event.get("ResourceProperties", {})
    bucket = props.get("BucketName", "")
    if not bucket:
        raise ValueError("BucketName is required")
    physical_id = f"intake-bucket-cors-{bucket}"

    if request_type == "Delete":
        try:
            s3.delete_bucket_cors(Bucket=bucket)
            logger.info("Removed browser-upload CORS from %s", bucket)
        except s3.exceptions.NoSuchBucket:
            logger.info("Bucket %s already gone; nothing to remove", bucket)
        return {"PhysicalResourceId": physical_id}

    origins = _origins(props)
    s3.put_bucket_cors(Bucket=bucket, CORSConfiguration={"CORSRules": [cors_rule(origins)]})
    logger.info("Browser-upload CORS on %s: %s", bucket, json.dumps(origins))
    return {"PhysicalResourceId": physical_id, "Data": {"AllowedOrigins": ",".join(origins)}}
