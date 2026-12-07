"""OpenSearch client factory with IAM SigV4 authentication.

Supports two credential modes, selected by whether ``OPENSEARCH_ROLE_ARN`` is set:

* **Ambient** (no role ARN) — signs with the Lambda's own execution role. Used by
  functions whose execution role IS the FGAC-mapped category role.
* **Assumed** (role ARN set) — assumes the named FGAC category role first. Used by
  functions that keep a private, least-privilege execution role and need OpenSearch
  access without inheriting everything else mapped into the shared category role.

The second mode exists because OpenSearch fine-grained access control authorizes
on the *caller's* role being mapped into a category. Before it, a function that
needed to write to OpenSearch had only one option — adopt the shared category role
as its execution role — which also handed it every permission any other function
on that role had been granted. The TypeScript client
(``backend/src/models/infra/search-client.ts``) has always assumed a role; this
brings the Python client to parity.
"""

import os

import boto3
from botocore.credentials import RefreshableCredentials
from opensearchpy import OpenSearch, RequestsHttpConnection
from requests_aws4auth import AWS4Auth

#: Session duration for an assumed FGAC role.
#:
#: The AWS minimum. Kept at the floor deliberately: the credentials only need to
#: outlive a single Lambda invocation, and a client is rebuilt per cold start
#: rather than cached across the credential lifetime, so a longer window buys
#: nothing and widens the blast radius of a leaked session.
_ASSUME_ROLE_DURATION_SECONDS = 900


def _refreshable_credentials(region: str):
    """Return a botocore credentials object that REFRESHES itself.

    Refreshable, not frozen, because callers cache the returned client in a
    module-level singleton for the life of a warm Lambda container (see e.g.
    ``pipelines/workers/pipelines_search_indexer``). A snapshot taken once at
    cold start therefore signs every later request too — and an assumed-role
    snapshot expires after ``_ASSUME_ROLE_DURATION_SECONDS``, so a container
    warm for longer than that starts getting 403s from OpenSearch that look like
    a permissions problem rather than an expiry.

    Args:
        region: AWS region, used only to name the STS session.

    Returns:
        A botocore credentials object with a ``get_frozen_credentials()`` method.
        ``AWS4Auth`` re-reads it per request through ``refreshable_credentials``.

    Raises:
        RuntimeError: If ``OPENSEARCH_ROLE_ARN`` is set but the role cannot be
            assumed, or if no credentials are available at all. Both are raised
            rather than silently degraded: falling back to ambient credentials
            when a role was explicitly configured would produce a 403 from
            OpenSearch instead, attributed to the request rather than to the
            missing assumption.
    """
    role_arn = os.environ.get("OPENSEARCH_ROLE_ARN", "").strip()

    if role_arn:
        sts = boto3.client("sts")
        session_name = f"opensearch-{region}"[:64]

        def _assume() -> dict:
            try:
                response = sts.assume_role(
                    RoleArn=role_arn,
                    RoleSessionName=session_name,
                    DurationSeconds=_ASSUME_ROLE_DURATION_SECONDS,
                )
            except Exception as exc:  # surface the cause verbatim
                msg = (
                    f"Failed to assume the OpenSearch FGAC role {role_arn}. The calling "
                    "role needs sts:AssumeRole on it and must be in its trust policy."
                )
                raise RuntimeError(msg) from exc

            assumed = response["Credentials"]
            return {
                "access_key": assumed["AccessKeyId"],
                "secret_key": assumed["SecretAccessKey"],
                "token": assumed["SessionToken"],
                "expiry_time": assumed["Expiration"].isoformat(),
            }

        # Re-assumes on its own when the session nears expiry, so the cached
        # client stays valid however long the container lives.
        return RefreshableCredentials.create_from_metadata(
            metadata=_assume(),
            refresh_using=_assume,
            method="sts-assume-role",
        )

    credentials = boto3.Session().get_credentials()
    if credentials is None:
        msg = "No AWS credentials are available to sign OpenSearch requests"
        raise RuntimeError(msg)
    # NOT frozen: botocore refreshes the ambient Lambda credentials in place, and
    # returning the live object lets AWS4Auth pick that up per request.
    return credentials


def get_client() -> OpenSearch:
    """Create an OpenSearch client with SigV4 authentication.

    Reads OPENSEARCH_REGION and OPENSEARCH_ENDPOINT from environment variables.
    Signs with the assumed FGAC role when OPENSEARCH_ROLE_ARN is set, otherwise
    with the current IAM credentials.

    Returns:
        Configured OpenSearch client.

    Raises:
        KeyError: If required environment variables are missing.
        RuntimeError: If credentials cannot be resolved.
    """
    region = os.environ["OPENSEARCH_REGION"]
    endpoint = os.environ["OPENSEARCH_ENDPOINT"]

    credentials = _refreshable_credentials(region)
    # `refreshable_credentials` re-reads the credentials object per request, so a
    # client cached for the life of a warm container keeps signing with valid
    # keys. Passing frozen strings instead would bake in a snapshot that expires.
    auth = AWS4Auth(
        region=region,
        service="es",
        refreshable_credentials=credentials,
    )

    return OpenSearch(
        hosts=[{"host": endpoint, "port": 443}],
        http_auth=auth,
        use_ssl=True,
        verify_certs=True,
        connection_class=RequestsHttpConnection,
    )
