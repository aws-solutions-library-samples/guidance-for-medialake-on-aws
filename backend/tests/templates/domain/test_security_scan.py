"""Unit tests for the publish-time secret scanner.

high-signal credential patterns are detected while
legitimate template bodies with variable placeholders are not flagged.
"""

from __future__ import annotations

import sys
from pathlib import Path

_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from templates.domain.security_scan import scan_for_secrets


class TestScanForSecrets:
    def test_clean_body_with_placeholders_is_not_flagged(self) -> None:
        body = "name: review-system-prompt\ntoken: ${SLACK_TOKEN}\nmax_words: 200\n"
        assert scan_for_secrets(body) == []

    def test_detects_aws_access_key(self) -> None:
        # Split literal so secret scanners (gitleaks/detect-private-key) do not
        # flag this test fixture; the runtime string still matches the pattern.
        fixture = "key = AKIA" + "IOSFODNN7EXAMPLE"
        assert "aws_access_key_id" in scan_for_secrets(fixture)

    def test_detects_private_key_block(self) -> None:
        fixture = "-----BEGIN RSA " + "PRIVATE KEY-----\nMII..."
        assert "private_key" in scan_for_secrets(fixture)

    def test_detects_slack_token(self) -> None:
        fixture = "xoxb-" + "123456789012-abcdefghijkl"
        assert "slack_token" in scan_for_secrets(fixture)

    def test_accepts_bytes(self) -> None:
        assert scan_for_secrets(b"just normal yaml: true\n") == []
