"""CloudFront signer, re-exported from ``shared_utilities.cloudfront_signer``.

The implementation moved to the shared layer so the asset service signs player URLs with
the same code. This module keeps the media domain's import path stable.
"""

from shared_utilities.cloudfront_signer import (  # noqa: F401
    COOKIE_KEY_PAIR_ID,
    COOKIE_POLICY,
    COOKIE_SIGNATURE,
    _as_private_key,
    _cf_b64,
    _sign_sha1,
    build_custom_policy,
    load_private_key,
    signed_cookies,
    signed_url,
)
