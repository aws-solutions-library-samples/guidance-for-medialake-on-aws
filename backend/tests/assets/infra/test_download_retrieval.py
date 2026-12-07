"""The download's retrieval adapter: resolve the file's connector, then ask its Worker.

What is asserted is what the connectors API would receive, and which answers fail the job
(``RetrievalRefused``) versus retry the step (any other exception).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.download_jobs import DownloadFile
from domain.download_ports import RetrievalRefused
from domain.storage_roots import MANAGED_DERIVED, Locator, StorageRoot
from infra import download_retrieval
from infra.download_retrieval import ConnectorRetrieval

FILE = DownloadFile(
    index=3,
    asset_id="a-1",
    archive_path="Cold.mov",
    bucket="customer-bucket",
    key="media/Cold.mov",
    size=10,
    representation_id="rep-1",
    component_id="c-1",
    location_id="loc-1",
    storage_class="DEEP_ARCHIVE",
    object_version_id="ov-1",
)


def _root(bucket: str = "customer-bucket") -> StorageRoot:
    return StorageRoot(
        root_id="conn-1",
        tenant_id="t1",
        locator=Locator(provider="s3", bucket=bucket, region="us-east-1"),
        config_rev=1,
    )


def _adapter(*, root_id: str = "conn-1", root: StorageRoot | None = None) -> ConnectorRetrieval:
    repo = MagicMock()
    repo.list_locations.return_value = [
        {"location_id": "other", "root_id": "managed:derived"},
        {"location_id": "loc-1", "root_id": root_id},
    ]
    roots = MagicMock()
    roots.get.return_value = _root() if root is None else root
    return ConnectorRetrieval(repo, roots)


def _request(adapter: ConnectorRetrieval, answer=(202, {})):
    with patch.object(
        download_retrieval.tier_commands, "request_tier_object", return_value=answer
    ) as sent:
        adapter.request("t1", FILE, days=7, retrieval_tier="Bulk", request_id="dl-j-3")
    return sent


def test_the_command_names_the_file_on_its_connector():
    sent = _request(_adapter())

    sent.assert_called_once()
    assert sent.call_args.args == ("t1",)
    assert sent.call_args.kwargs["connector_id"] == "conn-1"
    assert sent.call_args.kwargs["body"] == {
        "command": "restore_archived",
        "key": "media/Cold.mov",
        "objectVersionId": "ov-1",
        "retrievalTier": "Bulk",
        "days": 7,
        "assetId": "a-1",
        "representationId": "rep-1",
        "requestId": "dl-j-3",
    }


def test_a_managed_root_is_refused_without_a_call():
    with pytest.raises(RetrievalRefused) as info:
        _request(_adapter(root_id=MANAGED_DERIVED))
    assert info.value.code == "RETRIEVAL_NOT_SUPPORTED"


def test_an_unknown_root_is_refused():
    adapter = _adapter()
    adapter._roots.get.return_value = None
    with pytest.raises(RetrievalRefused) as info:
        _request(adapter)
    assert info.value.code == "ROOT_NOT_FOUND"


def test_a_file_outside_its_connectors_bucket_is_refused():
    """The connectors API restores the key in the connector's bucket, a different object."""
    with pytest.raises(RetrievalRefused) as info:
        _request(_adapter(root=_root(bucket="another-bucket")))
    assert info.value.code == "RETRIEVAL_NOT_SUPPORTED"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ((404, {}), "CONNECTOR_NOT_FOUND"),
        ((422, {"error": {"code": "CONNECTOR_NOT_PROVISIONED", "message": "no queue"}}), None),
        ((400, {"error": {"code": "KEY_OUTSIDE_PREFIX"}}), "KEY_OUTSIDE_PREFIX"),
    ],
)
def test_a_4xx_is_a_refusal_with_the_connectors_code(answer, code):
    with pytest.raises(RetrievalRefused) as info:
        _request(_adapter(), answer=answer)
    assert info.value.code == (code or answer[1]["error"]["code"])


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_5xx_or_throttle_raises_for_a_retry(status):
    with pytest.raises(RuntimeError):
        _request(_adapter(), answer=(status, {}))
