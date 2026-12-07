"""Deploy-time selection helpers used by ``app.py``.

Kept out of ``app.py`` so they can be unit tested: ``app.py`` chdirs and synthesizes
at import time.

* :func:`select_environments` — honour ``-c environment=dev[,prod]``.
* :func:`resolve_environment_account` — keep an account-bound environment away from
  credentials for another account.
* :func:`resolve_cloudfront_inputs` — per-environment custom domain / WAF inputs,
  with the legacy global ``-c`` context values as a deprecated fallback.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from config.errors import ConfigurationError
from config.models.merged_models import MergedConfig
from config.models.yaml_models import (
    CloudFrontCustomDomainConfig,
    _validate_cloudfront_web_acl_arn,
)

#: Context keys that used to configure CloudFront for EVERY environment in the app.
LEGACY_CLOUDFRONT_CONTEXT_KEYS: tuple[str, ...] = (
    "custom_domain_name",
    "hosted_zone_id",
    "hosted_zone_name",
    "certificate_arn",
    "web_acl_arn",
)


def select_environments(configured: list[str], requested: str | None) -> list[str]:
    """Environments to synthesize.

    ``requested`` is the ``-c environment=`` context value: a comma-separated list
    of environment names, or empty/None for every configured environment (the
    historical behaviour). Unknown names fail loudly rather than silently
    synthesizing nothing.
    """
    if not requested or not str(requested).strip():
        return list(configured)
    names = [n.strip() for n in str(requested).split(",") if n.strip()]
    unknown = [n for n in names if n not in configured]
    if unknown:
        raise ConfigurationError(
            f"-c environment names unknown environment(s): {', '.join(unknown)}",
            field_path="environment",
            expected=f"one or more of: {', '.join(configured)}",
            suggestion="Check the environment names in infra/deploy-config.yaml",
        )
    # Preserve deploy-config order, drop duplicates.
    return [n for n in configured if n in names]


def resolve_environment_account(
    environment: str,
    bound_account: str | None,
    caller_account: str | None,
    *,
    explicitly_requested: bool,
) -> tuple[str | None, str | None]:
    """Return ``(account, skip_reason)`` for an environment.

    * Unbound environment: the caller's account, never skipped (historical behaviour).
    * Bound, caller unknown (offline synth): the bound account.
    * Bound, caller matches: the bound account.
    * Bound, caller differs: skipped with a reason — unless the operator named this
      environment with ``-c environment=``, which is an error, because they asked
      for something the credentials cannot deliver.
    """
    if not bound_account or not caller_account or bound_account == caller_account:
        return bound_account or caller_account, None
    reason = (
        f"environment '{environment}' is bound to account {bound_account}, "
        f"but the current credentials are for account {caller_account}"
    )
    if explicitly_requested:
        raise ConfigurationError(
            reason,
            field_path=f"environments.{environment}.account_id",
            suggestion="Deploy with credentials for that account, or change account_id",
        )
    return None, reason


@dataclass(frozen=True)
class CloudFrontInputs:
    """Resolved CloudFront inputs for one environment."""

    custom_domain: CloudFrontCustomDomainConfig | None
    #: Existing CLOUDFRONT-scope ACL to attach (no ACL is created when set).
    web_acl_arn: str | None
    #: Legacy context keys that were used (for the deprecation warning).
    legacy_keys_used: tuple[str, ...] = ()

    @property
    def domain_name(self) -> str | None:
        return self.custom_domain.domain_name if self.custom_domain else None


def resolve_cloudfront_inputs(
    config: MergedConfig,
    get_context: Callable[[str], object],
    *,
    environment_count: int,
) -> CloudFrontInputs:
    """Per-environment CloudFront inputs.

    ``deploy-config.yaml`` (``cloudfront.custom_domain``, ``cloudfront.waf.web_acl_arn``)
    wins. The legacy ``-c custom_domain_name/hosted_zone_*/certificate_arn/web_acl_arn``
    context values still work for one release, but they apply to EVERY environment in
    the app run, so they are refused when more than one environment is synthesized —
    that is how one environment's certificate ended up on another's distribution.
    """
    legacy = {k: get_context(k) for k in LEGACY_CLOUDFRONT_CONTEXT_KEYS}
    used = tuple(k for k, v in legacy.items() if v)
    if used and environment_count > 1:
        raise ConfigurationError(
            f"-c {', '.join(used)} apply to every environment but "
            f"{environment_count} environments are being synthesized",
            field_path="context",
            suggestion=(
                "Move them to cloudfront.custom_domain / cloudfront.waf.web_acl_arn in "
                "deploy-config.yaml, or add -c environment=<name>"
            ),
        )

    edge = config.cloudfront_edge
    custom_domain = edge.custom_domain
    if custom_domain is None and legacy["custom_domain_name"]:
        try:
            custom_domain = CloudFrontCustomDomainConfig(
                domain_name=str(legacy["custom_domain_name"]),
                hosted_zone_id=legacy["hosted_zone_id"] or None,
                hosted_zone_name=legacy["hosted_zone_name"] or None,
                certificate_arn=legacy["certificate_arn"] or None,
            )
        except ValueError as exc:
            raise ConfigurationError(
                f"invalid -c custom domain context: {exc}", field_path="context"
            ) from exc

    web_acl_arn = edge.waf.web_acl_arn
    if not web_acl_arn and legacy["web_acl_arn"]:
        try:
            web_acl_arn = _validate_cloudfront_web_acl_arn(str(legacy["web_acl_arn"]))
        except ValueError as exc:
            raise ConfigurationError(str(exc), field_path="context.web_acl_arn") from exc

    return CloudFrontInputs(
        custom_domain=custom_domain, web_acl_arn=web_acl_arn, legacy_keys_used=used
    )
