from unittest.mock import MagicMock

from infra.event_source_toggle import ToggleStatus, set_event_source_enabled


def _client(mappings):
    c = MagicMock()
    c.list_event_source_mappings.return_value = {"EventSourceMappings": mappings}
    return c


def test_disables_an_enabled_mapping():
    c = _client([{"UUID": "esm-1", "State": "Enabled"}])
    r = set_event_source_enabled(c, queue_arn="arn:q", function_name="fn", enabled=False)
    c.update_event_source_mapping.assert_called_once_with(UUID="esm-1", Enabled=False)
    assert r.status is ToggleStatus.UPDATED and r.uuid == "esm-1"


def test_noop_when_already_in_desired_state():
    c = _client([{"UUID": "esm-1", "State": "Disabled"}])
    r = set_event_source_enabled(c, queue_arn="arn:q", function_name="fn", enabled=False)
    c.update_event_source_mapping.assert_not_called()
    assert r.status is ToggleStatus.NO_OP


def test_not_found_when_no_mapping():
    c = _client([])
    r = set_event_source_enabled(c, queue_arn="arn:q", function_name="fn", enabled=True)
    c.update_event_source_mapping.assert_not_called()
    assert r.status is ToggleStatus.NOT_FOUND


def test_transitional_state_reports_pending():
    c = _client([{"UUID": "esm-1", "State": "Disabling"}])
    r = set_event_source_enabled(c, queue_arn="arn:q", function_name="fn", enabled=True)
    c.update_event_source_mapping.assert_not_called()
    assert r.status is ToggleStatus.PENDING
