"""The answer of a worker's ``check_setup``: parsed strictly; a connector passes with no ``fail``."""

from __future__ import annotations

import copy

import pytest

from connectors.domain.setup_check import (
    MAX_CHECKS,
    SetupCheckInvalid,
    parse_setup_check,
)


def _check(name="sign_in", status="pass", code="", message="ok"):
    return {"name": name, "status": status, "code": code, "message": message}


def _answer(*checks, ok=None):
    rows = list(checks) or [_check()]
    if ok is None:
        ok = all(c["status"] != "fail" for c in rows)
    return {"ok": ok, "checks": rows}


class TestPassing:
    def test_all_pass(self):
        result = parse_setup_check(
            _answer(_check("sign_in"), _check("read"), _check("events", code="EVENTS_SEEN"))
        )
        assert result.passed and not result.failures and not result.warnings
        assert [c.name for c in result.checks] == ["sign_in", "read", "events"]

    def test_a_warning_does_not_block(self):
        result = parse_setup_check(
            _answer(
                _check("sign_in"),
                _check("events", "warn", "NO_EVENTS_YET", "no event has arrived yet"),
            )
        )
        assert result.passed is True
        assert [c.code for c in result.warnings] == ["NO_EVENTS_YET"]

    def test_one_failure_blocks_and_is_named(self):
        result = parse_setup_check(
            _answer(
                _check("sign_in"),
                _check("read", "fail", "ACCESS_DENIED", "the role cannot list the bucket"),
                _check("events", "warn", "NO_EVENTS_YET"),
            )
        )
        assert result.passed is False
        assert [(c.name, c.code) for c in result.failures] == [("read", "ACCESS_DENIED")]
        assert len(result.warnings) == 1

    def test_the_wire_form_round_trips(self):
        answer = _answer(_check("sign_in"), _check("read", "fail", "X", "no"))
        assert parse_setup_check(answer).as_wire() == answer
        assert parse_setup_check(parse_setup_check(answer).as_wire()).as_wire() == answer

    def test_a_long_message_is_cut(self):
        result = parse_setup_check(_answer(_check(message="m" * 900)))
        assert len(result.checks[0].message) == 500


class TestShapesAreRefused:
    @pytest.mark.parametrize(
        "payload",
        [None, [], "ok", 1, True, {}, {"ok": True}, {"checks": []}, {"ok": True, "checks": []}],
    )
    def test_not_an_answer(self, payload):
        with pytest.raises(SetupCheckInvalid):
            parse_setup_check(payload)

    def test_an_extra_key(self):
        answer = {**_answer(), "extra": 1}
        with pytest.raises(SetupCheckInvalid, match="exactly the keys ok and checks"):
            parse_setup_check(answer)

    @pytest.mark.parametrize("ok", [None, "true", 1, 0, []])
    def test_ok_must_be_a_boolean(self, ok):
        with pytest.raises(SetupCheckInvalid, match="ok must be"):
            parse_setup_check({"ok": ok, "checks": [_check()]})

    @pytest.mark.parametrize("checks", ["x", {}, None, 3])
    def test_checks_must_be_a_list(self, checks):
        with pytest.raises(SetupCheckInvalid, match="checks must be a list"):
            parse_setup_check({"ok": True, "checks": checks})

    def test_too_many_checks(self):
        rows = [_check(f"c{i}") for i in range(MAX_CHECKS + 1)]
        with pytest.raises(SetupCheckInvalid, match="checks must be a list"):
            parse_setup_check({"ok": True, "checks": rows})
        assert parse_setup_check(_answer(*rows[:MAX_CHECKS])).passed

    @pytest.mark.parametrize("row", ["pass", None, [], 3])
    def test_a_row_must_be_an_object(self, row):
        with pytest.raises(SetupCheckInvalid, match=r"checks\[0\] must have exactly"):
            parse_setup_check({"ok": True, "checks": [row]})

    @pytest.mark.parametrize("missing", ["name", "status", "code", "message"])
    def test_a_row_missing_a_key(self, missing):
        row = _check()
        row.pop(missing)
        with pytest.raises(SetupCheckInvalid, match="exactly the keys"):
            parse_setup_check({"ok": True, "checks": [row]})

    def test_a_row_with_an_extra_key(self):
        with pytest.raises(SetupCheckInvalid, match="exactly the keys"):
            parse_setup_check({"ok": True, "checks": [{**_check(), "detail": "x"}]})

    @pytest.mark.parametrize("status", ["PASS", "ok", "error", "", None, True, 1])
    def test_an_unknown_status(self, status):
        with pytest.raises(SetupCheckInvalid, match="status must be one of"):
            parse_setup_check({"ok": True, "checks": [_check(status=status)]})

    @pytest.mark.parametrize("name", ["", "1x", "a b", None, 3, "x" * 65])
    def test_a_bad_name(self, name):
        with pytest.raises(SetupCheckInvalid, match="name must be"):
            parse_setup_check({"ok": True, "checks": [_check(name=name)]})

    @pytest.mark.parametrize("code", ["1x", "a b", None, 3, "x" * 65])
    def test_a_bad_code(self, code):
        with pytest.raises(SetupCheckInvalid, match="code must be"):
            parse_setup_check({"ok": True, "checks": [_check(code=code)]})

    @pytest.mark.parametrize("message", [None, 3, ["x"]])
    def test_a_bad_message(self, message):
        with pytest.raises(SetupCheckInvalid, match="message must be a string"):
            parse_setup_check({"ok": True, "checks": [_check(message=message)]})

    def test_a_name_twice(self):
        with pytest.raises(SetupCheckInvalid, match="listed twice"):
            parse_setup_check(_answer(_check("read"), _check("read")))


class TestOkMustAgreeWithTheChecks:
    def test_ok_true_with_a_failure_is_refused(self):
        answer = _answer(_check("read", "fail", "X"), ok=True)
        with pytest.raises(SetupCheckInvalid, match="contradicts"):
            parse_setup_check(answer)

    def test_ok_false_without_a_failure_is_refused(self):
        with pytest.raises(SetupCheckInvalid, match="contradicts"):
            parse_setup_check(_answer(_check("read", "warn", "X"), ok=False))

    def test_the_answer_is_not_changed(self):
        answer = _answer(_check("read", "fail", "X"))
        before = copy.deepcopy(answer)
        parse_setup_check(answer)
        assert answer == before
