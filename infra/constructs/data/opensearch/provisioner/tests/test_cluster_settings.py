"""The persistent cluster settings step (design.md 20.6).

The setting under test is the one that makes a missing per-tenant content index stay
missing instead of being auto-created with guessed mappings, so these tests pin the three
things that could silently undo it: a skip that was not really a match, a PUT whose
response does not carry the value, and a nested response read as "absent".
"""

from __future__ import annotations

import json

import pytest
from cluster_settings import apply_cluster_settings

AUTO_CREATE = "action.auto_create_index"
EXCLUSIONS = "-assets_*,-segments_*,-entities_*,-vectors_*,+*"
DESIRED = {AUTO_CREATE: EXCLUSIONS}


class _Transport:
    def __init__(self, get_response, put_response=None):
        self._get = get_response
        self._put = put_response
        self.requests: list[tuple[str, str, str | None]] = []

    def perform_request(self, method, path, body=None, **_kwargs):
        self.requests.append((method, path, body))
        if method == "GET":
            return self._get
        if self._put is None:
            return {"acknowledged": True, "persistent": {AUTO_CREATE: EXCLUSIONS}}
        return self._put


class _Client:
    def __init__(self, transport):
        self.transport = transport


def _client(get_response, put_response=None) -> tuple[_Client, _Transport]:
    transport = _Transport(get_response, put_response)
    return _Client(transport), transport


class TestApply:
    def test_a_fresh_cluster_gets_the_setting_as_persistent(self):
        client, transport = _client({"persistent": {}, "transient": {}, "defaults": {}})

        assert apply_cluster_settings(client, DESIRED) == "updated"

        methods = [method for method, _path, _body in transport.requests]
        assert methods == ["GET", "PUT"], "one read, then one write"
        _method, path, body = transport.requests[1]
        assert path.startswith("/_cluster/settings")
        # PERSISTENT, not transient: a transient setting is lost on a full cluster
        # restart, and the exclusions are what stop an auto-created dynamic index.
        assert json.loads(body) == {"persistent": DESIRED}

    def test_a_live_match_is_skipped(self):
        """A re-invoked custom resource must not churn cluster state it agrees with."""
        client, transport = _client({"persistent": {AUTO_CREATE: EXCLUSIONS}})

        assert apply_cluster_settings(client, DESIRED) == "unchanged"

        assert [m for m, _p, _b in transport.requests] == ["GET"]

    def test_a_nested_response_is_flattened_before_it_is_compared(self):
        """An engine that ignores ``flat_settings`` must still read as a match.

        Without flattening, the nested form reads as "the setting is absent" and the
        provisioner writes on every deploy — harmless, but it hides a real drift behind
        a write that always happens.
        """
        client, transport = _client({"persistent": {"action": {"auto_create_index": EXCLUSIONS}}})

        assert apply_cluster_settings(client, DESIRED) == "unchanged"
        assert [m for m, _p, _b in transport.requests] == ["GET"]

    def test_a_different_live_value_is_overwritten(self):
        client, _transport = _client({"persistent": {AUTO_CREATE: "+*"}})

        assert apply_cluster_settings(client, DESIRED) == "updated"

    def test_a_default_only_value_is_not_a_match(self):
        """The value must be PERSISTENT: a default is not a setting this deploy made."""
        client, transport = _client({"persistent": {}, "defaults": {AUTO_CREATE: EXCLUSIONS}})

        assert apply_cluster_settings(client, DESIRED) == "updated"
        assert [m for m, _p, _b in transport.requests] == ["GET", "PUT"]

    def test_the_read_asks_for_defaults_and_flat_keys(self):
        client, transport = _client({"persistent": {}})

        apply_cluster_settings(client, DESIRED)

        _method, path, _body = transport.requests[0]
        assert "include_defaults=true" in path
        assert "flat_settings=true" in path


class TestFailLoud:
    def test_a_put_that_records_nothing_raises(self):
        """The deploy must fail rather than report a setting the cluster did not keep."""
        client, _transport = _client({"persistent": {}}, put_response={"acknowledged": True})

        with pytest.raises(RuntimeError, match="did not record"):
            apply_cluster_settings(client, DESIRED)

    def test_a_put_that_records_another_value_raises(self):
        client, _transport = _client(
            {"persistent": {}}, put_response={"persistent": {AUTO_CREATE: "+*"}}
        )

        with pytest.raises(RuntimeError, match="auto_create_index"):
            apply_cluster_settings(client, DESIRED)

    def test_a_transport_error_propagates(self):
        """The provisioner's retry wrapper decides what is transient, not this module."""

        class _Broken:
            def perform_request(self, *_args, **_kwargs):
                raise ConnectionError("TLS reset")

        with pytest.raises(ConnectionError):
            apply_cluster_settings(_Client(_Broken()), DESIRED)

    def test_no_settings_is_a_no_op(self):
        client, transport = _client({"persistent": {}})

        assert apply_cluster_settings(client, {}) == "unchanged"
        assert transport.requests == []
