"""Capability policy: baseline refusals and the security-exception mechanism."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from models.runtime.capability_policy import (
    EXCEPTION_MAX_DAYS,
    EXCEPTION_WARN_DAYS,
    PROFILE_CLASSES,
    audit_exceptions,
    check,
    load_exception_record,
)
from models.runtime.errors import CapabilityRefusedError, ErrorCode, RegistryError

from .paths import REAL_EXCEPTIONS

#: TEST FIXTURE ONLY — written to tmp_path, never to the real policy file. It waives every
#: baseline requirement sagemaker-serverless fails for the ``package`` class.
_FIXTURE = """---
id: MRX-9001
driver: sagemaker-serverless
profile_class: package
waives: [network-isolated, no-general-egress, image-by-digest, bundle-digest-verified]
reviewer: test-fixture-reviewer
approved_on: 2026-01-01
expires_on: {expires}
reason: TEST FIXTURE ONLY; proves the exception mechanism and grants nothing.
---
# Test fixture
"""

TODAY = date(2026, 11, 7)


@pytest.fixture()
def exceptions_dir(tmp_path: Path) -> Path:
    d = tmp_path / "model-runtime-exceptions"
    d.mkdir()
    (d / "sagemaker-serverless-package.md").write_text(_FIXTURE.format(expires="2099-12-31"))
    return d


def _entry(registry, driver_id):
    return registry.versions(driver_id)[-1]


@pytest.mark.parametrize("profile", PROFILE_CLASSES)
def test_sagemaker_async_meets_every_phase_1_profile(real_registry, profile) -> None:
    decision = check(
        _entry(real_registry, "sagemaker-async"), profile, accelerator="nvidia-gpu", today=TODAY
    )
    assert decision.waived == {}


@pytest.mark.parametrize("profile", ["package", "hub-import"])
def test_lambda_container_meets_the_non_llm_profiles(real_registry, profile) -> None:
    check(_entry(real_registry, "lambda-container"), profile, today=TODAY)


def test_lambda_container_is_refused_for_llm_profiles(real_registry) -> None:
    with pytest.raises(CapabilityRefusedError) as exc:
        check(_entry(real_registry, "lambda-container"), "llm", today=TODAY)
    assert exc.value.code is ErrorCode.DRIVER_CAPABILITY_REFUSED
    assert exc.value.failed_requirements == ("async-invocation",)


def test_an_accelerator_the_driver_lacks_is_refused(real_registry) -> None:
    with pytest.raises(CapabilityRefusedError) as exc:
        check(
            _entry(real_registry, "lambda-container"),
            "package",
            accelerator="nvidia-gpu",
            today=TODAY,
        )
    assert exc.value.failed_requirements == ("accelerator",)


@pytest.mark.parametrize("profile", PROFILE_CLASSES)
def test_sagemaker_serverless_is_refused_for_every_profile(real_registry, profile) -> None:
    with pytest.raises(CapabilityRefusedError) as exc:
        check(_entry(real_registry, "sagemaker-serverless"), profile, today=TODAY)
    assert {"network-isolated", "no-general-egress"} <= set(exc.value.failed_requirements)


def test_sagemaker_serverless_is_accepted_only_under_the_test_exception(
    real_registry, exceptions_dir
) -> None:
    entry = _entry(real_registry, "sagemaker-serverless")
    with pytest.raises(CapabilityRefusedError):
        check(entry, "package", exceptions_dir=exceptions_dir, today=TODAY)  # not referenced
    decision = check(
        entry, "package", exception_ids=["MRX-9001"], exceptions_dir=exceptions_dir, today=TODAY
    )
    assert set(decision.waived.values()) == {"MRX-9001"}
    # The record covers one (driver, profile class) pair only.
    for other in ("hub-import", "llm"):
        with pytest.raises(CapabilityRefusedError):
            check(
                entry, other, exception_ids=["MRX-9001"], exceptions_dir=exceptions_dir, today=TODAY
            )


def test_an_expired_exception_waives_nothing(real_registry, exceptions_dir) -> None:
    with pytest.raises(CapabilityRefusedError):
        check(
            _entry(real_registry, "sagemaker-serverless"),
            "package",
            exception_ids=["MRX-9001"],
            exceptions_dir=exceptions_dir,
            today=date(2100, 1, 1),
        )


def test_a_referenced_exception_must_exist(real_registry, tmp_path) -> None:
    with pytest.raises(CapabilityRefusedError):
        check(
            _entry(real_registry, "sagemaker-serverless"),
            "package",
            exception_ids=["MRX-9001"],
            exceptions_dir=tmp_path,
            today=TODAY,
        )


def test_a_referenced_id_must_match_the_record(real_registry, exceptions_dir) -> None:
    with pytest.raises(CapabilityRefusedError):
        check(
            _entry(real_registry, "sagemaker-serverless"),
            "package",
            exception_ids=["MRX-0001"],
            exceptions_dir=exceptions_dir,
            today=TODAY,
        )


@pytest.mark.parametrize(
    ("name", "body"),
    [
        ("wrong-name.md", _FIXTURE.format(expires="2099-12-31")),
        ("sagemaker-serverless-package.md", "no front matter"),
        ("sagemaker-serverless-package.md", _FIXTURE.format(expires="2025-01-01")),
        (
            "sagemaker-serverless-package.md",
            _FIXTURE.format(expires="2099-12-31").replace(
                "reviewer: test-fixture-reviewer", "reviewer: ''"
            ),
        ),
    ],
    ids=["filename-mismatch", "no-frontmatter", "expires-before-approval", "no-reviewer"],
)
def test_malformed_exception_records_are_refused(tmp_path, name, body) -> None:
    path = tmp_path / name
    path.write_text(body)
    with pytest.raises(RegistryError):
        load_exception_record(path)


def test_no_real_exception_record_grants_anything() -> None:
    """Adding one is a security-reviewed MR that updates this test with its decision."""
    records = (
        sorted(p for p in REAL_EXCEPTIONS.glob("*.md") if p.name != "README.md")
        if REAL_EXCEPTIONS.is_dir()
        else []
    )
    assert records == [], f"unexpected security exception records: {records}"


# ---------------------------------------------------------------------------
# Exception expiry in CI
# ---------------------------------------------------------------------------


def test_every_real_exception_record_is_valid_and_not_about_to_expire(real_registry) -> None:
    """The CI check: run on every push, against today's date."""
    problems = audit_exceptions(REAL_EXCEPTIONS, real_registry.driver_ids, today=date.today())
    assert problems == [], "\n".join(problems)


def _write(d: Path, **over: str) -> Path:
    fields = {
        "id": "MRX-9001",
        "driver": "sagemaker-serverless",
        "profile_class": "package",
        "waives": "[network-isolated]",
        "approved_on": "2026-11-01",
        "expires_on": "2027-05-01",
    } | over
    name = f"{fields['driver']}-{fields['profile_class']}.md"
    body = "\n".join(f"{k}: {v}" for k, v in fields.items())
    (d / name).write_text(
        f"---\n{body}\nreviewer: test-fixture-reviewer\nreason: TEST FIXTURE ONLY\n---\n"
    )
    return d / name


DRIVERS = ["sagemaker-async", "lambda-container", "sagemaker-serverless"]


def test_a_current_exception_passes_the_audit(tmp_path: Path) -> None:
    _write(tmp_path)
    assert audit_exceptions(tmp_path, DRIVERS, today=TODAY) == []


@pytest.mark.parametrize(
    ("over", "today", "fragment"),
    [
        ({"expires_on": "2026-11-07"}, TODAY, "expired on"),
        ({"expires_on": "2026-11-20"}, TODAY, "renew or remove"),
        ({"approved_on": "2026-01-01", "expires_on": "2027-06-01"}, TODAY, "longer than"),
        ({"driver": "no-such-driver"}, TODAY, "not in the registry"),
        ({"waives": "[network-isolated, not-a-requirement]"}, TODAY, "not requirements"),
        ({"waives": "[async-invocation]"}, TODAY, "not requirements"),
    ],
)
def test_the_audit_refuses(tmp_path: Path, over: dict, today: date, fragment: str) -> None:
    _write(tmp_path, **over)
    problems = audit_exceptions(tmp_path, DRIVERS, today=today)
    assert any(fragment in p for p in problems), problems


def test_the_audit_warns_exactly_inside_the_window(tmp_path: Path) -> None:
    from datetime import timedelta

    expires = TODAY + timedelta(days=EXCEPTION_WARN_DAYS + 1)
    _write(tmp_path, expires_on=expires.isoformat())
    assert audit_exceptions(tmp_path, DRIVERS, today=TODAY) == []
    later = TODAY + timedelta(days=1)
    assert audit_exceptions(tmp_path, DRIVERS, today=later)
    assert EXCEPTION_MAX_DAYS == 365


def test_the_audit_reports_a_malformed_record_and_skips_the_readme(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("# How to add an exception\n")
    (tmp_path / "sagemaker-serverless-llm.md").write_text("no front matter\n")
    problems = audit_exceptions(tmp_path, DRIVERS, today=TODAY)
    assert len(problems) == 1 and "no YAML front matter" in problems[0]
