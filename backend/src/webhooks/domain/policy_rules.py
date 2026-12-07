"""Which auth policies a tenant may use — platform ceiling, then tenant settings.

Checked twice: when a policy is saved (refuse with a reason) and on every delivery
(deny with a code). The second check is what makes tightening a tenant setting — or
the platform ceiling — take effect on existing endpoints without editing each one.
"""

from __future__ import annotations

from shared_utilities.webhooks.verifiers import (
    AuthPolicy,
    VerifierConfigError,
    validate_verifier,
)

from .models import Endpoint, PlatformWebhookLimits, TenantWebhookSettings

__all__ = ["PolicyNotPermitted", "check_policy_permitted", "validate_policy_for_save"]


class PolicyNotPermitted(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


def _allowed(platform: PlatformWebhookLimits, tenant: TenantWebhookSettings) -> frozenset[str]:
    if tenant.allowed_verifiers is None:
        return platform.allowed_verifiers
    return platform.allowed_verifiers & tenant.allowed_verifiers


def check_policy_permitted(
    policy: AuthPolicy,
    platform: PlatformWebhookLimits,
    tenant: TenantWebhookSettings,
) -> None:
    """Raise :class:`PolicyNotPermitted` if the settings forbid this policy.

    Does not validate verifier configs (that is :func:`validate_policy_for_save`); a
    stored config that no longer validates is denied by policy evaluation itself.
    """
    allowed = _allowed(platform, tenant)
    proves_origin = False
    for spec in policy.verifiers:
        if spec.type not in allowed:
            raise PolicyNotPermitted(
                "verifier_not_allowed", f"verifier '{spec.type}' is not allowed for this tenant"
            )
        if spec.type == "url_secret" and not (
            platform.allow_url_secret_auth and tenant.allow_url_secret_auth
        ):
            raise PolicyNotPermitted(
                "url_secret_not_allowed",
                "URL-only authentication must be enabled by the platform and the tenant",
            )
        try:
            verifier, _config = validate_verifier(spec)
        except VerifierConfigError:
            continue
        proves_origin = proves_origin or verifier.proves_origin

    if tenant.require_signature:
        # In ``any`` mode one non-proving verifier alone would admit a request, so every
        # verifier must prove origin; in ``all`` mode one proving verifier suffices.
        if policy.mode.value == "any":
            for spec in policy.verifiers:
                try:
                    verifier, _ = validate_verifier(spec)
                except VerifierConfigError:
                    continue
                if not verifier.proves_origin:
                    raise PolicyNotPermitted(
                        "signature_required",
                        "this tenant requires every alternative to prove origin",
                    )
        elif not proves_origin:
            raise PolicyNotPermitted(
                "signature_required", "this tenant requires a signature or secret verifier"
            )


def validate_policy_for_save(
    endpoint: Endpoint,
    platform: PlatformWebhookLimits,
    tenant: TenantWebhookSettings,
) -> None:
    """Every check a policy must pass before it is stored.

    Raises:
        PolicyNotPermitted: a verifier config is invalid, a ``secretRef`` names no
            resolved secret, or the settings forbid the policy.
    """
    for spec in endpoint.auth.verifiers:
        try:
            _verifier, config = validate_verifier(spec)
        except VerifierConfigError as exc:
            raise PolicyNotPermitted("verifier_config_invalid", str(exc)) from exc
        ref = getattr(config, "secret_ref", None)
        if ref and endpoint.secret(ref) is None:
            raise PolicyNotPermitted(
                "secret_unresolved", f"secretRef '{ref}' is not a resolved integration"
            )
    check_policy_permitted(endpoint.auth, platform, tenant)
