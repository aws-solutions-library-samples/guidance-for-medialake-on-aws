"""The ``resources`` block of a connector template: extra queue-fed worker functions."""

from __future__ import annotations

import copy

import pytest

from connectors.domain.declaration import DeclarationError, WorkerFunction, declaration_of

_BASE = {
    "name": "drive-connector",
    "parameters": [
        {"name": "integrationId", "type": "integration_reference", "label": "Account"},
        {
            "name": "maxCopyRuns",
            "type": "number",
            "label": "Copy runs at once",
            "integer": True,
            "min": 2,
            "max": 50,
            "default": 8,
        },
        {"name": "label", "type": "text", "label": "Label"},
    ],
    "capabilities": ["poll", "sources"],
}

_COPY = {
    "name": "copy",
    "handler": "copy_handler.handler",
    "timeout_seconds": 1800,
    "memory_mb": 3008,
    "batch_size": 1,
    "concurrency_setting": "maxCopyRuns",
}


def _template(*functions, **overrides):
    template = copy.deepcopy(_BASE)
    template["resources"] = {"functions": [copy.deepcopy(f) for f in functions]}
    template.update(overrides)
    return template


def test_a_template_without_resources_declares_no_functions():
    assert declaration_of(_BASE, strict=True).functions == ()


def test_a_declared_function_is_read_with_its_settings():
    (fn,) = declaration_of(_template(_COPY), strict=True).functions
    assert fn == WorkerFunction(
        name="copy",
        handler="copy_handler.handler",
        timeout_seconds=1800,
        memory_mb=3008,
        ephemeral_storage_mb=512,
        batch_size=1,
        concurrency_setting="maxCopyRuns",
    )
    assert fn.queue_url_variable == "COPY_QUEUE_URL"


def test_defaults_apply_to_an_unstated_limit():
    (fn,) = declaration_of(
        _template({"name": "scan", "handler": "scan.handler"}), strict=True
    ).functions
    assert (fn.timeout_seconds, fn.memory_mb, fn.batch_size, fn.concurrency_setting) == (
        900,
        1024,
        1,
        None,
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [(8, 8), (2, 2), (1, 2), (None, None), (True, None), ("8", None)],
)
def test_the_concurrency_cap_comes_from_the_setting_with_lambdas_floor(value, expected):
    (fn,) = declaration_of(_template(_COPY), strict=True).functions
    assert fn.max_concurrency({"maxCopyRuns": value}) == expected


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"name": "Copy"}, "lower-case letters"),
        ({"name": "c"}, "lower-case letters"),
        ({"name": "copyfunctionsx"}, "lower-case letters"),
        ({"handler": "copy-handler.handler"}, "module.function"),
        ({"handler": "handler"}, "module.function"),
        ({"timeout_seconds": 1801}, "from 1 to 1800"),
        ({"timeout_seconds": True}, "from 1 to 1800"),
        ({"memory_mb": 64}, "from 128 to 10240"),
        ({"ephemeral_storage_mb": 20000}, "from 512 to 10240"),
        ({"batch_size": 11}, "from 1 to 10"),
        ({"concurrency_setting": "label"}, "integer parameter"),
        ({"concurrency_setting": "missing"}, "integer parameter"),
        ({"region": "x"}, "unknown keys"),
    ],
)
def test_a_malformed_function_is_refused(change, message):
    with pytest.raises(DeclarationError, match=message):
        declaration_of(_template({**_COPY, **change}), strict=True)


_REPORT = {"name": "report", "handler": "report_handler.handler", "concurrency": 2}


def test_a_function_may_declare_a_fixed_concurrency_cap():
    (fn,) = declaration_of(_template(_REPORT), strict=True).functions
    assert (fn.concurrency, fn.concurrency_setting) == (2, None)
    assert fn.max_concurrency({}) == 2
    assert fn.max_concurrency({"maxCopyRuns": 8}) == 2


@pytest.mark.parametrize("value", [1, 0, 1001, True, "2", None])
def test_a_fixed_concurrency_cap_is_from_2_to_1000(value):
    with pytest.raises(DeclarationError, match="concurrency must be an integer from 2 to 1000"):
        declaration_of(_template({**_REPORT, "concurrency": value}), strict=True)


def test_a_function_declares_one_concurrency_cap_at_most():
    with pytest.raises(DeclarationError, match="keep one"):
        declaration_of(_template({**_COPY, "concurrency": 4}), strict=True)


def test_a_concurrency_setting_must_not_allow_fewer_than_two_runs():
    template = _template(_COPY)
    template["parameters"][1]["min"] = 1
    with pytest.raises(DeclarationError, match="min of at least 2"):
        declaration_of(template, strict=True)


def test_a_function_name_is_unique():
    with pytest.raises(DeclarationError, match="declared twice"):
        declaration_of(_template(_COPY, _COPY), strict=True)


def test_functions_need_the_poll_shape():
    with pytest.raises(DeclarationError, match="poll capability"):
        declaration_of(_template(_COPY, capabilities=["sync", "browse"]), strict=True)


@pytest.mark.parametrize("raw", [[_COPY], {"functions": [_COPY], "queues": []}, {"functions": {}}])
def test_resources_has_one_shape(raw):
    template = copy.deepcopy(_BASE)
    template["resources"] = raw
    with pytest.raises(DeclarationError, match="resources"):
        declaration_of(template, strict=True)


def test_at_most_four_functions():
    names = ["aa", "bb", "cc", "dd", "ee"]
    with pytest.raises(DeclarationError, match="at most 4"):
        declaration_of(_template(*({**_COPY, "name": n} for n in names)), strict=True)


def test_resources_without_parameters_is_an_authoring_error():
    template = {"name": "x", "resources": {"functions": [_COPY]}}
    with pytest.raises(DeclarationError, match="resources"):
        declaration_of(template, strict=True)


def test_a_published_template_with_a_bad_block_reads_as_undeclared():
    """Read paths stay lenient: a published template is immutable."""
    declaration = declaration_of(_template({**_COPY, "name": "Bad"}))
    assert not declaration.declared
    assert declaration.functions == ()


# --------------------------------------------------------------------------- webhook block


def _webhook_template(**webhook):
    template = copy.deepcopy(_BASE)
    template["capabilities"] = ["poll", "sources", "notify"]
    template["webhook"] = {"profile": "box", "signing_keys_from": "integrationId", **webhook}
    return template


def test_a_webhook_block_names_the_profile_and_where_the_keys_are():
    declared = declaration_of(_webhook_template(), strict=True).webhook
    assert declared.profile == "box" and declared.keys_on_integration
    assert declared.signing_keys_from == "integrationId"
    only_profile = declaration_of(_webhook_template(signing_keys_from=None), strict=True).webhook
    assert only_profile.profile == "box" and not only_profile.keys_on_integration


def test_a_template_without_the_block_has_the_platforms_default():
    assert declaration_of(_BASE, strict=True).webhook is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"profile": "Box Profile"}, "profile"),
        ({"profile": 3}, "profile"),
        ({"signing_keys_from": "label"}, "integration_reference"),
        ({"signing_keys_from": "nope"}, "integration_reference"),
        ({"extra": 1}, "keys"),
    ],
)
def test_a_malformed_webhook_block_is_refused(change, message):
    with pytest.raises(DeclarationError, match=message):
        declaration_of(_webhook_template(**change), strict=True)


def test_the_block_needs_the_notify_capability():
    template = _webhook_template()
    template["capabilities"] = ["poll", "sources"]
    with pytest.raises(DeclarationError, match="notify"):
        declaration_of(template, strict=True)


def test_a_malformed_block_reads_as_undeclared_when_not_strict():
    assert not declaration_of(_webhook_template(profile="X"), strict=False).declared
