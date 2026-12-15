"""Every admitted licence states its name, its text and whether it limits commercial use."""

import pytest

from models.runtime import hf_catalog
from models.runtime.api.models import license_info_response
from models.runtime.licenses import LICENSES
from models.runtime.manifest import ALLOWED_LICENSES, SCOPED_LICENSES

NON_COMMERCIAL = {"LicenseRef-FLUX-Non-Commercial", "LicenseRef-FLUX-1-dev-Non-Commercial"}


def test_the_table_covers_exactly_the_admitted_licences():
    assert set(LICENSES) == ALLOWED_LICENSES


def test_every_licence_links_its_text():
    for info in LICENSES.values():
        assert info.url.startswith("https://") and info.name


def test_non_commercial_licences_are_flagged():
    flagged = {k for k, v in LICENSES.items() if v.commercial_use == "non-commercial"}
    assert flagged == NON_COMMERCIAL


def test_restricted_licences_say_what_the_restriction_is():
    for key, info in LICENSES.items():
        if info.commercial_use != "allowed":
            assert info.note, key


def test_every_scoped_licence_is_admitted_and_scoped_copies_agree():
    assert set(SCOPED_LICENSES) <= ALLOWED_LICENSES
    assert hf_catalog.SCOPED_LICENSES == SCOPED_LICENSES


def test_each_non_open_licence_is_scoped_to_named_repositories():
    open_ids = {"Apache-2.0", "MIT", "BSD-3-Clause", "CC-BY-4.0"}
    assert set(SCOPED_LICENSES) == ALLOWED_LICENSES - open_ids


@pytest.mark.parametrize("license_id", sorted(ALLOWED_LICENSES))
def test_the_api_carries_the_licence_facts(license_id):
    body = license_info_response(license_id)
    assert body is not None and body.commercial_use == LICENSES[license_id].commercial_use


def test_an_unknown_licence_has_no_info():
    assert license_info_response("Proprietary") is None
