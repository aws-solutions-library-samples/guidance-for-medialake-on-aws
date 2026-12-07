"""Unit tests for create_rollover_index() in indices.py."""

from unittest.mock import MagicMock

import pytest

from constructs.data.opensearch.provisioner.indices import (
    create_rollover_index,
    resolve_write_index,
)


@pytest.fixture()
def mock_client():
    """Return an OpenSearch client mock with indices namespace."""
    client = MagicMock()
    return client


class TestSkipWhenWriteAliasExists:
    """Tests for the skip path — write alias already exists."""

    def test_skips_creation_when_write_alias_exists(self, mock_client):
        """When write alias exists, create should NOT be called."""
        mock_client.indices.exists_alias.return_value = True

        create_rollover_index(
            mock_client,
            "activity-logs-000001",
            "activity-logs-write",
            "activity-logs-read",
        )

        mock_client.indices.exists_alias.assert_called_once_with(name="activity-logs-write")
        mock_client.indices.create.assert_not_called()

    def test_checks_write_alias_not_index_name(self, mock_client):
        """Existence check uses write alias name, not the index name."""
        mock_client.indices.exists_alias.return_value = True

        create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
        )

        # Must check alias, not index
        mock_client.indices.exists_alias.assert_called_once_with(name="audit-logs-write")
        mock_client.indices.exists.assert_not_called()


class TestCreateWhenWriteAliasDoesNotExist:
    """Tests for the create path — write alias does not exist."""

    def test_creates_index_with_both_aliases(self, mock_client):
        """When write alias does not exist, index is created with both aliases."""
        mock_client.indices.exists_alias.return_value = False

        create_rollover_index(
            mock_client,
            "activity-logs-000001",
            "activity-logs-write",
            "activity-logs-read",
        )

        mock_client.indices.create.assert_called_once()
        call_kwargs = mock_client.indices.create.call_args
        assert call_kwargs.kwargs["index"] == "activity-logs-000001"

        body = call_kwargs.kwargs["body"]
        aliases = body["aliases"]
        assert "activity-logs-write" in aliases
        assert "activity-logs-read" in aliases

    def test_write_alias_has_is_write_index_true(self, mock_client):
        """Write alias must have is_write_index set to True."""
        mock_client.indices.exists_alias.return_value = False

        create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
        )

        body = mock_client.indices.create.call_args.kwargs["body"]
        assert body["aliases"]["audit-logs-write"] == {"is_write_index": True}

    def test_read_alias_has_no_write_flag(self, mock_client):
        """Read alias should have empty config (no is_write_index)."""
        mock_client.indices.exists_alias.return_value = False

        create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
        )

        body = mock_client.indices.create.call_args.kwargs["body"]
        assert body["aliases"]["audit-logs-read"] == {}

    def test_no_settings_or_mappings_in_body(self, mock_client):
        """Creation body must NOT include settings or mappings — rely on index template."""
        mock_client.indices.exists_alias.return_value = False

        create_rollover_index(
            mock_client,
            "activity-logs-000001",
            "activity-logs-write",
            "activity-logs-read",
        )

        body = mock_client.indices.create.call_args.kwargs["body"]
        assert "settings" not in body
        assert "mappings" not in body

    def test_body_contains_only_aliases_key(self, mock_client):
        """The creation body should contain only the aliases key."""
        mock_client.indices.exists_alias.return_value = False

        create_rollover_index(
            mock_client,
            "activity-logs-000001",
            "activity-logs-write",
            "activity-logs-read",
        )

        body = mock_client.indices.create.call_args.kwargs["body"]
        assert list(body.keys()) == ["aliases"]


class TestMappingConvergenceOnAnExistingStream:
    """An index template governs CREATION only, so a live stream needs converging.

    Adding a field to a template fixes fresh accounts and does nothing for
    deployed ones until the next rollover. That gap kept every actor-attributed
    audit event being rejected with 400: the index worker promotes
    ``performed_by``/``severity`` to the top level and the ``dynamic: strict``
    audit mapping did not declare them, so the template fix alone would have left
    every existing environment still rejecting them.
    """

    MAPPINGS = {
        "dynamic": "strict",
        "properties": {
            "event_id": {"type": "keyword"},
            "performed_by": {"type": "keyword"},
            "severity": {"type": "keyword"},
        },
    }

    def test_converges_the_live_write_index_when_mappings_are_supplied(self, mock_client):
        mock_client.indices.exists_alias.return_value = True
        # Never rolled over: the write alias resolves to the single initial index.
        mock_client.indices.get_alias.return_value = {
            "audit-logs-000001": {"aliases": {"audit-logs-write": {}}},
        }

        result = create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
            self.MAPPINGS,
        )

        assert result == "converged"
        mock_client.indices.put_mapping.assert_called_once_with(
            index="audit-logs-000001", body=self.MAPPINGS
        )
        mock_client.indices.create.assert_not_called()

    def test_it_targets_the_concrete_write_index_after_a_rollover(self, mock_client):
        """Convergence must hit the live write index by NAME, never the alias.

        After a rollover the write alias spans BOTH generations. put_mapping
        against the alias fans out to every member, so a type change (e.g.
        object -> flat_object) is attempted on the sealed -000001 too and 400s
        with an illegal merge, even though only the live write index -000002 needs
        it. Regression guard for that bug: resolve the is_write_index member.
        """
        mock_client.indices.exists_alias.return_value = True
        mock_client.indices.get_alias.return_value = {
            "audit-logs-000001": {"aliases": {"audit-logs-write": {"is_write_index": False}}},
            "audit-logs-000002": {"aliases": {"audit-logs-write": {"is_write_index": True}}},
        }

        create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
            self.MAPPINGS,
        )

        target = mock_client.indices.put_mapping.call_args.kwargs["index"]
        assert target == "audit-logs-000002"
        assert target != "audit-logs-write"  # never the alias
        assert target != "audit-logs-000001"  # never the sealed old generation

    def test_omitting_mappings_preserves_the_previous_skip_behaviour(self, mock_client):
        """Streams that do not opt in must be completely unaffected."""
        mock_client.indices.exists_alias.return_value = True

        result = create_rollover_index(
            mock_client,
            "activity-logs-000001",
            "activity-logs-write",
            "activity-logs-read",
        )

        assert result == "unchanged"
        mock_client.indices.put_mapping.assert_not_called()
        mock_client.indices.create.assert_not_called()

    def test_a_type_conflict_is_reported_but_not_fatal(self, mock_client):
        """A drifted live index cannot be fixed in place.

        Raising would block every data-plane deploy on an index that is already
        broken — including the deploy that ships the remedy.
        """
        from opensearchpy.exceptions import RequestError

        mock_client.indices.exists_alias.return_value = True
        mock_client.indices.get_alias.return_value = {
            "audit-logs-000001": {"aliases": {"audit-logs-write": {}}},
        }
        mock_client.indices.put_mapping.side_effect = RequestError(
            400, "illegal_argument_exception", {}
        )

        result = create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
            self.MAPPINGS,
        )

        assert result == "conflict"

    def test_creation_still_relies_on_the_template(self, mock_client):
        """On the create path the template supplies the mapping — do not duplicate it.

        Passing mappings into `create` as well would let the two drift, which is
        the whole failure mode being fixed here.
        """
        mock_client.indices.exists_alias.return_value = False

        result = create_rollover_index(
            mock_client,
            "audit-logs-000001",
            "audit-logs-write",
            "audit-logs-read",
            self.MAPPINGS,
        )

        assert result == "created"
        body = mock_client.indices.create.call_args.kwargs["body"]
        assert "mappings" not in body
        mock_client.indices.put_mapping.assert_not_called()


class TestResolveWriteIndex:
    """The write alias must resolve to the concrete index receiving documents.

    A rollover alias spans every generation it has pointed at; put_mapping must
    target the live write index by name, never the alias (which fans out to all
    members, including sealed old generations that cannot accept a type change).
    """

    def test_single_member_alias_returns_that_index(self, mock_client):
        """Never rolled over: one member, so it is the write target."""
        mock_client.indices.get_alias.return_value = {
            "audit-logs-000001": {"aliases": {"audit-logs-write": {}}},
        }

        assert resolve_write_index(mock_client, "audit-logs-write") == "audit-logs-000001"

    def test_multi_member_alias_returns_the_is_write_index_member(self, mock_client):
        """After a rollover, exactly one member carries is_write_index: true."""
        mock_client.indices.get_alias.return_value = {
            "audit-logs-000001": {"aliases": {"audit-logs-write": {"is_write_index": False}}},
            "audit-logs-000002": {"aliases": {"audit-logs-write": {"is_write_index": True}}},
        }

        assert resolve_write_index(mock_client, "audit-logs-write") == "audit-logs-000002"

    def test_ambiguous_multi_member_falls_back_to_the_alias(self, mock_client):
        """Multiple members, none flagged — an ISM rollover never produces this.

        Fall back to the alias so behaviour is no worse than before rather than
        raising inside a non-fatal converge path.
        """
        mock_client.indices.get_alias.return_value = {
            "audit-logs-000001": {"aliases": {"audit-logs-write": {}}},
            "audit-logs-000002": {"aliases": {"audit-logs-write": {}}},
        }

        assert resolve_write_index(mock_client, "audit-logs-write") == "audit-logs-write"
