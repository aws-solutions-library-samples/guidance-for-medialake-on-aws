"""The hosted sign-in pages: managed login, with Media Lake's style on every client that
shows them. A client with no style has no sign-in pages, so a missing one locks people out.
"""

from __future__ import annotations

import base64
import json
import re

import pytest
from aws_cdk.assertions import Template

from constructs.core.managed_login_branding import managed_login_settings

BRANDING = "AWS::Cognito::ManagedLoginBranding"


@pytest.fixture(scope="module")
def auth_template() -> Template:
    from tests.unit.test_auth_agents_clients import template  # noqa: PLC0415

    return template.__wrapped__()


@pytest.fixture(scope="module")
def mcp_template() -> Template:
    from tests.stacks.test_mcp_access_stack import _template  # noqa: PLC0415

    return _template()


def _hosted_ui_clients(template: Template) -> dict[str, dict]:
    """Clients that send a person to the hosted pages: the authorization code grant."""
    return {
        logical_id: res
        for logical_id, res in template.find_resources("AWS::Cognito::UserPoolClient").items()
        if "code" in (res["Properties"].get("AllowedOAuthFlows") or [])
    }


def _styled_clients(template: Template) -> set[str]:
    return {
        res["Properties"]["ClientId"]["Ref"] for res in template.find_resources(BRANDING).values()
    }


def test_the_domain_serves_managed_login(auth_template) -> None:
    (domain,) = auth_template.find_resources("AWS::Cognito::UserPoolDomain").values()
    assert domain["Properties"]["ManagedLoginVersion"] == 2


def test_every_client_with_sign_in_pages_has_a_style(auth_template, mcp_template) -> None:
    for template in (auth_template, mcp_template):
        clients = _hosted_ui_clients(template)
        assert clients, "expected at least one client with the authorization code grant"
        assert set(clients) == _styled_clients(template)


def test_machine_clients_get_no_style(auth_template) -> None:
    machine = {
        logical_id
        for logical_id, res in auth_template.find_resources("AWS::Cognito::UserPoolClient").items()
        if (res["Properties"].get("AllowedOAuthFlows") or []) == ["client_credentials"]
    }
    assert machine and not machine & _styled_clients(auth_template)


def test_the_domain_waits_for_its_clients_styles(auth_template) -> None:
    """On an upgrade the switch to managed login must come after the styles exist."""
    (domain,) = auth_template.find_resources("AWS::Cognito::UserPoolDomain").values()
    assert set(auth_template.find_resources(BRANDING)) <= set(domain.get("DependsOn") or [])


def test_the_style_is_media_lakes_in_light_and_dark(auth_template) -> None:
    for res in auth_template.find_resources(BRANDING).values():
        props = res["Properties"]
        assert "UseCognitoProvidedValues" not in props
        settings = props["Settings"]
        assert settings == managed_login_settings()
        assert settings["categories"]["global"]["colorSchemeMode"] == "DYNAMIC"
        assert settings["components"]["form"]["logo"]["enabled"] is True
        button = settings["components"]["primaryButton"]
        assert button["lightMode"]["defaults"] == {
            "backgroundColor": "2563ebff",
            "textColor": "ffffffff",
        }
        # White text on the brand blue came out near-black in dark mode (seen live, 3.6:1),
        # so the dark fill is a light blue with dark text (7:1).
        assert button["darkMode"]["defaults"] == {
            "backgroundColor": "60a5faff",
            "textColor": "0f172aff",
        }
        assets = {(a["Category"], a["ColorMode"]) for a in props["Assets"]}
        assert assets == {
            (category, mode)
            for category in ("FORM_LOGO", "PAGE_BACKGROUND", "FAVICON_SVG")
            for mode in ("LIGHT", "DARK")
        }
        for asset in props["Assets"]:
            svg = base64.b64decode(asset["Bytes"]).decode("utf-8")
            assert asset["Extension"] == "SVG" and svg.startswith("<svg ")
            # Cognito refuses a logo outside 1:1 to 4:1, and ``role``/``aria-label`` on
            # the root element (both seen live as a failed deploy).
            root = svg[: svg.index(">")]
            assert " role=" not in root and "aria-label" not in root
            if asset["Category"] == "FORM_LOGO":
                width, height = (
                    float(re.search(rf' {k}="([\d.]+)"', root).group(1))
                    for k in ("width", "height")
                )
                assert 1 <= width / height <= 4
            # Artwork only: nothing that runs or loads from elsewhere.
            assert not re.search(r"<script|\bon\w+=|href=|url\(\s*['\"]?https?:", svg, re.I)


def test_every_colour_is_eight_hex_digits() -> None:
    def colours(node, path=""):
        if isinstance(node, dict):
            for key, value in node.items():
                yield from colours(value, f"{path}.{key}")
        elif isinstance(node, str) and path.lower().endswith("color"):
            yield path, node

    found = list(colours(managed_login_settings()))
    assert len(found) > 100
    bad = [(p, v) for p, v in found if not re.fullmatch(r"[0-9a-fA-F]{8}", v)]
    assert not bad, json.dumps(bad[:5])
