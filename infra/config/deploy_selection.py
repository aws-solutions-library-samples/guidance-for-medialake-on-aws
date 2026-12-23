"""Deploy-time selection helpers used by ``app.py``.

Kept out of ``app.py`` so they can be unit tested: ``app.py`` chdirs and synthesizes
at import time.

* :func:`select_environments` — honour ``-c environment=dev[,prod]``.
* :func:`resolve_environment_account` — keep an account-bound environment away from
  credentials for another account.
* :func:`resolve_cloudfront_inputs` — per-environment custom domain / WAF inputs;
  the removed global ``-c`` CloudFront context values fail the synth.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from config.errors import ConfigurationError
from config.models.merged_models import MergedConfig
from config.models.yaml_models import CloudFrontCustomDomainConfig

#: Removed context keys that used to configure CloudFront for EVERY environment in the
#: app, and the deploy-config.yaml setting that replaced each.
REMOVED_CLOUDFRONT_CONTEXT_KEYS: dict[str, str] = {
    "custom_domain_name": "cloudfront.custom_domain.domain_name",
    "hosted_zone_id": "cloudfront.custom_domain.hosted_zone_id",
    "hosted_zone_name": "cloudfront.custom_domain.hosted_zone_name",
    "certificate_arn": "cloudfront.custom_domain.certificate_arn",
    "web_acl_arn": "cloudfront.waf.web_acl_arn",
}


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

    @property
    def domain_name(self) -> str | None:
        return self.custom_domain.domain_name if self.custom_domain else None


def resolve_cloudfront_inputs(
    config: MergedConfig,
    get_context: Callable[[str], object],
) -> CloudFrontInputs:
    """Per-environment CloudFront inputs from ``deploy-config.yaml``.

    ``cloudfront.custom_domain`` and ``cloudfront.waf.web_acl_arn`` are the only inputs.
    The old ``-c custom_domain_name/hosted_zone_*/certificate_arn/web_acl_arn`` context
    values applied to EVERY environment in the app run (that is how one environment's
    certificate ended up on another's distribution). They are refused, not ignored, so a
    deploy that still passes one does not quietly lose its domain or WAF.
    """
    used = [k for k in REMOVED_CLOUDFRONT_CONTEXT_KEYS if get_context(k)]
    if used:
        moves = ", ".join(f"{k} -> {REMOVED_CLOUDFRONT_CONTEXT_KEYS[k]}" for k in used)
        raise ConfigurationError(
            f"-c {', '.join(used)} no longer configure CloudFront",
            field_path="context",
            suggestion=f"Set them per environment in deploy-config.yaml instead: {moves}",
        )

    edge = config.cloudfront_edge
    return CloudFrontInputs(custom_domain=edge.custom_domain, web_acl_arn=edge.waf.web_acl_arn)
