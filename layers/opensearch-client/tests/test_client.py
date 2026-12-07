"""Unit tests for opensearch_client.client module."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def _mock_env(monkeypatch):
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")


@pytest.fixture
def mock_credentials():
    creds = MagicMock()
    creds.access_key = "AKIAIOSFODNN7EXAMPLE"
    creds.secret_key = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    creds.token = "FwoGZXIvYXdzEBY"
    frozen = MagicMock()
    frozen.access_key = creds.access_key
    frozen.secret_key = creds.secret_key
    frozen.token = creds.token
    return frozen


@patch("opensearch_client.client.OpenSearch")
@patch("opensearch_client.client.AWS4Auth")
@patch("opensearch_client.client.boto3.Session")
@pytest.mark.usefixtures("_mock_env")
def test_get_client_returns_configured_instance(
    mock_session, mock_auth, mock_opensearch, mock_credentials
):
    mock_session.return_value.get_credentials.return_value = mock_credentials

    from opensearch_client.client import get_client

    client = get_client()

    mock_opensearch.assert_called_once()
    call_kwargs = mock_opensearch.call_args[1]
    assert call_kwargs["hosts"] == [{"host": "search-test.us-east-1.es.amazonaws.com", "port": 443}]
    assert call_kwargs["use_ssl"] is True
    assert call_kwargs["verify_certs"] is True
    assert client is mock_opensearch.return_value


@patch("opensearch_client.client.OpenSearch")
@patch("opensearch_client.client.AWS4Auth")
@patch("opensearch_client.client.boto3.Session")
def test_get_client_missing_region_raises(mock_session, mock_auth, mock_opensearch, monkeypatch):
    monkeypatch.setenv("OPENSEARCH_ENDPOINT", "search-test.us-east-1.es.amazonaws.com")
    monkeypatch.delenv("OPENSEARCH_REGION", raising=False)

    from opensearch_client.client import get_client

    with pytest.raises(KeyError):
        get_client()


@patch("opensearch_client.client.OpenSearch")
@patch("opensearch_client.client.AWS4Auth")
@patch("opensearch_client.client.boto3.Session")
def test_get_client_missing_endpoint_raises(mock_session, mock_auth, mock_opensearch, monkeypatch):
    monkeypatch.setenv("OPENSEARCH_REGION", "us-east-1")
    monkeypatch.delenv("OPENSEARCH_ENDPOINT", raising=False)

    from opensearch_client.client import get_client

    with pytest.raises(KeyError):
        get_client()


# ---------------------------------------------------------------------------
# FGAC role assumption
# ---------------------------------------------------------------------------


class TestRoleAssumption:
    """OPENSEARCH_ROLE_ARN selects assumed credentials over ambient ones.

    This mode exists so a function can keep a private, least-privilege execution
    role and still reach OpenSearch: fine-grained access control authorizes on
    the caller's role being mapped into a category, so ambient credentials from
    an unmapped role are rejected with a 403 no matter what IAM allows.

    The alternative — adopting the shared category role as the execution role —
    also works, but hands the function every permission any other function on
    that role holds.
    """

    @patch("opensearch_client.client.OpenSearch")
    @patch("opensearch_client.client.AWS4Auth")
    @patch("opensearch_client.client.boto3")
    @pytest.mark.usefixtures("_mock_env")
    def test_assumes_the_role_and_signs_with_its_credentials(
        self, mock_boto3, mock_auth, mock_opensearch, monkeypatch
    ):
        monkeypatch.setenv("OPENSEARCH_ROLE_ARN", "arn:aws:iam::123456789012:role/fgac-search")
        sts = MagicMock()
        sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "ASIA_ASSUMED",
                "SecretAccessKey": "assumed-secret",
                "SessionToken": "assumed-token",
                # RefreshableCredentials needs an expiry to know when to re-assume.
                "Expiration": datetime.now(timezone.utc) + timedelta(minutes=15),
            }
        }
        mock_boto3.client.return_value = sts

        from opensearch_client.client import get_client

        get_client()

        mock_boto3.client.assert_called_once_with("sts")
        assert sts.assume_role.call_args.kwargs["RoleArn"] == (
            "arn:aws:iam::123456789012:role/fgac-search"
        )
        # The signer receives the ASSUMED credentials, not the ambient ones — as a
        # REFRESHABLE object, because the assumed session expires in 15 minutes
        # while callers cache this client for the life of a warm container.
        refreshable = mock_auth.call_args.kwargs["refreshable_credentials"]
        frozen = refreshable.get_frozen_credentials()
        assert frozen.access_key == "ASIA_ASSUMED"
        assert frozen.secret_key == "assumed-secret"
        assert frozen.token == "assumed-token"
        # And the ambient session is never consulted.
        mock_boto3.Session.assert_not_called()

    @patch("opensearch_client.client.OpenSearch")
    @patch("opensearch_client.client.AWS4Auth")
    @patch("opensearch_client.client.boto3")
    @pytest.mark.usefixtures("_mock_env")
    def test_the_assumed_session_is_re_assumed_when_it_expires(
        self, mock_boto3, mock_auth, mock_opensearch, monkeypatch
    ):
        """The reason this is refreshable rather than frozen.

        Callers cache the client in a module-level singleton, so a container warm
        for longer than the session duration would otherwise sign every later
        request with expired keys — a 403 from OpenSearch that reads like a
        permissions problem rather than an expiry.
        """
        monkeypatch.setenv("OPENSEARCH_ROLE_ARN", "arn:aws:iam::123456789012:role/fgac-search")
        sts = MagicMock()
        sts.assume_role.side_effect = [
            {
                "Credentials": {
                    "AccessKeyId": "ASIA_FIRST",
                    "SecretAccessKey": "first",
                    "SessionToken": "first-token",
                    # Already expired, so the next read must re-assume.
                    "Expiration": datetime.now(timezone.utc) - timedelta(minutes=1),
                }
            },
            {
                "Credentials": {
                    "AccessKeyId": "ASIA_SECOND",
                    "SecretAccessKey": "second",
                    "SessionToken": "second-token",
                    "Expiration": datetime.now(timezone.utc) + timedelta(minutes=15),
                }
            },
        ]
        mock_boto3.client.return_value = sts

        from opensearch_client.client import get_client

        get_client()

        refreshable = mock_auth.call_args.kwargs["refreshable_credentials"]
        assert refreshable.get_frozen_credentials().access_key == "ASIA_SECOND"
        assert sts.assume_role.call_count == 2

    @patch("opensearch_client.client.OpenSearch")
    @patch("opensearch_client.client.AWS4Auth")
    @patch("opensearch_client.client.boto3")
    @pytest.mark.usefixtures("_mock_env")
    def test_session_name_stays_within_the_sts_limit(
        self, mock_boto3, mock_auth, mock_opensearch, monkeypatch
    ):
        """STS caps RoleSessionName at 64 characters and rejects longer ones."""
        monkeypatch.setenv("OPENSEARCH_ROLE_ARN", "arn:aws:iam::123456789012:role/fgac")
        monkeypatch.setenv("OPENSEARCH_REGION", "a" * 200)
        sts = MagicMock()
        sts.assume_role.return_value = {
            "Credentials": {
                "AccessKeyId": "k",
                "SecretAccessKey": "s",
                "SessionToken": "t",
                "Expiration": datetime.now(timezone.utc) + timedelta(minutes=15),
            }
        }
        mock_boto3.client.return_value = sts

        from opensearch_client.client import get_client

        get_client()

        assert len(sts.assume_role.call_args.kwargs["RoleSessionName"]) <= 64

    @patch("opensearch_client.client.OpenSearch")
    @patch("opensearch_client.client.AWS4Auth")
    @patch("opensearch_client.client.boto3")
    @pytest.mark.usefixtures("_mock_env")
    def test_a_failed_assumption_raises_rather_than_degrading(
        self, mock_boto3, mock_auth, mock_opensearch, monkeypatch
    ):
        """Falling back to ambient credentials would surface as a 403 from
        OpenSearch, attributed to the request instead of to the missing
        assumption — which is the harder failure to diagnose of the two."""
        monkeypatch.setenv("OPENSEARCH_ROLE_ARN", "arn:aws:iam::123456789012:role/fgac")
        sts = MagicMock()
        sts.assume_role.side_effect = Exception("AccessDenied")
        mock_boto3.client.return_value = sts

        from opensearch_client.client import get_client

        with pytest.raises(RuntimeError, match="Failed to assume"):
            get_client()

    @patch("opensearch_client.client.OpenSearch")
    @patch("opensearch_client.client.AWS4Auth")
    @patch("opensearch_client.client.boto3")
    @pytest.mark.usefixtures("_mock_env")
    def test_an_empty_role_arn_uses_ambient_credentials(
        self, mock_boto3, mock_auth, mock_opensearch, monkeypatch
    ):
        """A blank env var is 'unset', not 'assume the empty role'."""
        monkeypatch.setenv("OPENSEARCH_ROLE_ARN", "   ")
        ambient = MagicMock()
        mock_boto3.Session.return_value.get_credentials.return_value = ambient

        from opensearch_client.client import get_client

        get_client()

        mock_boto3.client.assert_not_called()
        # The LIVE credentials object, not a frozen snapshot: callers cache this
        # client for the life of a warm container, so AWS4Auth has to be able to
        # re-read the credentials per request.
        assert mock_auth.call_args.kwargs["refreshable_credentials"] is ambient
        assert mock_auth.call_args.kwargs["service"] == "es"

    @patch("opensearch_client.client.OpenSearch")
    @patch("opensearch_client.client.AWS4Auth")
    @patch("opensearch_client.client.boto3")
    @pytest.mark.usefixtures("_mock_env")
    def test_missing_ambient_credentials_are_named(
        self, mock_boto3, mock_auth, mock_opensearch, monkeypatch
    ):
        monkeypatch.delenv("OPENSEARCH_ROLE_ARN", raising=False)
        mock_boto3.Session.return_value.get_credentials.return_value = None

        from opensearch_client.client import get_client

        with pytest.raises(RuntimeError, match="No AWS credentials"):
            get_client()
