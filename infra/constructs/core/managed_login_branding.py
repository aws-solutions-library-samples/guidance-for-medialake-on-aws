"""Media Lake's style for Cognito managed login (the hosted sign-in pages).

The user pool's domain serves managed login (version 2), not the classic hosted UI. With
managed login, an app client shows sign-in pages only once it has a style of its own
(``AWS::Cognito::ManagedLoginBranding``, one per client), so every client that sends a
person to the hosted pages gets one from here: the web client, the external MCP client
and each MCP client family. Clients that only use ``client_credentials`` have no pages.

The style is the files beside this module, in ``managed_login/``:

- ``settings.json``: Cognito's full settings document (its defaults with Media Lake's
  colours, radii and logo placement), for light and dark; the page follows the device's
  colour scheme (``colorSchemeMode: DYNAMIC``).
- ``logo-*.svg``, ``background-*.svg``, ``favicon.svg``: the artwork, as SVG text.

Nothing here changes how sign-in works: no flow, scope, callback or client setting.
"""

from __future__ import annotations

import base64
import json
from functools import cache
from pathlib import Path

from aws_cdk import aws_cognito as cognito

from constructs._cdk import Construct

_DIR = Path(__file__).with_name("managed_login")

#: (Cognito asset category, colour mode, file). Cognito takes each as base64 text.
_ASSETS: tuple[tuple[str, str, str], ...] = (
    ("FORM_LOGO", "DARK", "logo-dark.svg"),
    ("FORM_LOGO", "LIGHT", "logo-light.svg"),
    ("PAGE_BACKGROUND", "DARK", "background-dark.svg"),
    ("PAGE_BACKGROUND", "LIGHT", "background-light.svg"),
    ("FAVICON_SVG", "DARK", "favicon.svg"),
    ("FAVICON_SVG", "LIGHT", "favicon.svg"),
)


@cache
def managed_login_settings() -> dict:
    """The settings document every client's style carries."""
    return json.loads((_DIR / "settings.json").read_text("utf-8"))


@cache
def _assets() -> tuple[tuple[str, str, str], ...]:
    return tuple(
        (category, mode, base64.b64encode((_DIR / name).read_bytes()).decode("ascii"))
        for category, mode, name in _ASSETS
    )


def add_managed_login_branding(
    scope: Construct,
    construct_id: str,
    *,
    user_pool: cognito.IUserPool,
    client: cognito.IUserPoolClient,
) -> cognito.CfnManagedLoginBranding:
    """Give ``client`` Media Lake's managed-login style. One per client: Cognito allows
    a client a single style, and a client with none has no sign-in pages."""
    return cognito.CfnManagedLoginBranding(
        scope,
        construct_id,
        user_pool_id=user_pool.user_pool_id,
        client_id=client.user_pool_client_id,
        settings=managed_login_settings(),
        assets=[
            cognito.CfnManagedLoginBranding.AssetTypeProperty(
                category=category, color_mode=mode, extension="SVG", bytes=data
            )
            for category, mode, data in _assets()
        ],
    )
