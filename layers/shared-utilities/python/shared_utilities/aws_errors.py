"""The AWS client error as a shared name, so domain code never imports botocore.

Infra adapters let the AWS error propagate (API routes read its Cognito code), and
domain services catch it by this name instead of importing ``botocore``.

shortcut: this is an alias, not a domain error type. Upgrade by having adapters
raise a domain error that carries the code, once the API routes stop reading
``e.response``.
"""

from botocore.exceptions import ClientError as AwsClientError

__all__ = ["AwsClientError"]
