"""The ``landing_bucket``, ``source_storage`` and ``setup`` blocks of a type definition."""

from __future__ import annotations

import copy

import pytest

from connectors.domain.declaration import (
    CAPABILITIES,
    DeclarationError,
    declaration_of,
    has_s3_storage_shape,
    version_policy_refusal,
)

_TEXT = {"type": "text", "label": "x"}

_TEMPLATE = {
    "name": "example",
    "parameters": [
        {"name": "sourceBucket", **_TEXT, "required": True},
        {"name": "projectId", **_TEXT},
        {"name": "clientId", **_TEXT},
        {"name": "count", "type": "number", "label": "n"},
    ],
    "capabilities": ["poll", "notify", "sync", "setup"],
    "landing_bucket": {"ingest": {"connector": "s3", "version": "1.1.0"}},
    "source_storage": {"provider": "gcs", "bucket": "sourceBucket", "account": "projectId"},
    "setup": {
        "kind": "git",
        "path": "customer/",
        "values": [
            {"name": "aws_account_id", "from": "aws_account_id"},
            {"name": "bucket_name", "from": "setting:sourceBucket"},
        ],
        "pack": "medialake_setup",
        "secrets": [{"name": "eventKey", "from": "webhook_key"}],
        "outputs": ["clientId"],
    },
}


def _template(**changes):
    template = copy.deepcopy(_TEMPLATE)
    for key, value in changes.items():
        if value is None:
            template.pop(key, None)
        else:
            template[key] = value
    return template


def _setup(**changes):
    setup = copy.deepcopy(_TEMPLATE["setup"])
    setup.update(changes)
    return _template(setup=setup)


def _refused(template, match):
    with pytest.raises(DeclarationError, match=match):
        declaration_of(template, strict=True)
    # A read path is lenient: the type is reported undeclared, never an exception.
    assert declaration_of(template).declared is False


def test_setup_is_a_capability():
    assert "setup" in CAPABILITIES


class TestParsed:
    def test_the_blocks_are_read(self):
        d = declaration_of(_TEMPLATE, strict=True)
        assert (d.landing_bucket.ingest_connector, d.landing_bucket.ingest_version) == (
            "s3",
            "1.1.0",
        )
        assert (d.source_storage.provider, d.source_storage.bucket, d.source_storage.account) == (
            "gcs",
            "sourceBucket",
            "projectId",
        )
        assert d.setup.kind == "git" and d.setup.path == "customer/"
        assert [(v.name, v.source, v.setting) for v in d.setup.values] == [
            ("aws_account_id", "aws_account_id", None),
            ("bucket_name", "setting:sourceBucket", "sourceBucket"),
        ]
        assert d.setup.pack == "medialake_setup"
        assert [(s.name, s.source) for s in d.setup.secrets] == [("eventKey", "webhook_key")]
        assert d.setup.outputs == ("clientId",)

    def test_a_type_without_the_blocks_has_none(self):
        d = declaration_of(_template(landing_bucket=None, source_storage=None, setup=None))
        # The setup capability still needs its block, so drop that too.
        assert d.declared is False
        d = declaration_of(
            _template(
                landing_bucket=None,
                source_storage=None,
                setup=None,
                capabilities=["poll"],
            ),
            strict=True,
        )
        assert d.landing_bucket is None and d.source_storage is None and d.setup is None
        wire = d.as_wire()
        assert not {"landingBucket", "sourceStorage", "setup"} & set(wire)

    def test_the_wire_carries_the_blocks(self):
        wire = declaration_of(_TEMPLATE, strict=True).as_wire()
        assert wire["landingBucket"] == {"ingest": {"connector": "s3", "version": "1.1.0"}}
        assert wire["sourceStorage"] == {
            "provider": "gcs",
            "bucket": "sourceBucket",
            "account": "projectId",
        }
        assert wire["setup"]["kind"] == "git"
        assert wire["setup"]["pack"] == "medialake_setup"
        assert wire["setup"]["values"][1] == {"name": "bucket_name", "from": "setting:sourceBucket"}
        assert wire["setup"]["secrets"] == [{"name": "eventKey", "from": "webhook_key"}]
        assert wire["setup"]["outputs"] == ["clientId"]
        assert "setup" in wire["capabilities"]

    def test_source_storage_resolves_the_settings_values(self):
        d = declaration_of(_TEMPLATE, strict=True)
        assert d.source_storage.resolve({"sourceBucket": " media ", "projectId": "p-1"}) == {
            "provider": "gcs",
            "bucket": "media",
            "account": "p-1",
        }
        assert d.source_storage.resolve({"sourceBucket": "media", "projectId": ""}) == {
            "provider": "gcs",
            "bucket": "media",
        }
        assert d.source_storage.resolve({}) == {"provider": "gcs"}

    def test_a_provider_alone_is_enough(self):
        d = declaration_of(_template(source_storage={"provider": "box"}), strict=True)
        assert d.source_storage.resolve({"sourceBucket": "ignored"}) == {"provider": "box"}

    def test_blocks_without_parameters_are_refused_strictly(self):
        template = {"name": "x", "landing_bucket": _TEMPLATE["landing_bucket"]}
        with pytest.raises(DeclarationError, match="need parameters"):
            declaration_of(template, strict=True)
        assert declaration_of(template).declared is False


class TestLandingBucket:
    @pytest.mark.parametrize(
        "block",
        [
            {},
            {"ingest": {"connector": "s3"}},
            {"ingest": {"version": "1.1.0"}},
            {"ingest": {"connector": "S3", "version": "1.1.0"}},
            {"ingest": {"connector": "s3", "version": "1.1"}},
            {"ingest": {"connector": "s3", "version": 1}},
            {"ingest": {"connector": "s3", "version": "1.1.0", "x": 1}},
            {"ingest": {"connector": "s3", "version": "1.1.0"}, "other": 1},
            "s3",
        ],
    )
    def test_a_malformed_block_is_refused(self, block):
        _refused(_template(landing_bucket=block), "landing_bucket")


class TestSourceStorage:
    @pytest.mark.parametrize(
        "block",
        [
            {"provider": "s3"},
            {"provider": "gcs", "bucket": "missing"},
            {"provider": "gcs", "bucket": "count"},
            {"provider": "gcs", "account": 3},
            {"provider": "gcs", "extra": "x"},
            {"bucket": "sourceBucket"},
            ["gcs"],
        ],
    )
    def test_a_malformed_block_is_refused(self, block):
        _refused(_template(source_storage=block), "source_storage")

    @pytest.mark.parametrize("provider", ["gcs", "azure-blob", "box"])
    def test_the_closed_provider_list_is_accepted(self, provider):
        d = declaration_of(_template(source_storage={"provider": provider}), strict=True)
        assert d.source_storage.provider == provider


class TestSetupBlock:
    def test_the_capability_needs_the_block(self):
        _refused(_template(setup=None), "needs a setup block")

    def test_the_block_needs_the_capability(self):
        _refused(_template(capabilities=["poll", "notify"]), "needs the setup capability")

    @pytest.mark.parametrize("kind", ["file", "git"])
    def test_both_kinds_are_accepted(self, kind):
        assert declaration_of(_setup(kind=kind), strict=True).setup.kind == kind

    @pytest.mark.parametrize("kind", ["zip", "", None, 1])
    def test_an_unknown_kind_is_refused(self, kind):
        _refused(_setup(kind=kind), "setup.kind")

    @pytest.mark.parametrize(
        "path",
        [
            "/customer",
            "../customer",
            "customer/../x",
            "a//b",
            "./customer",
            "customer/./x",
            "",
            None,
            3,
            "a b",
            "a\\b",
            "x" * 201,
            ".hidden/..",
        ],
    )
    def test_a_bad_path_is_refused(self, path):
        _refused(_setup(path=path), "setup.path")

    @pytest.mark.parametrize("path", ["customer", "customer/", "a/b-c/d_e.f"])
    def test_a_folder_path_is_accepted(self, path):
        assert declaration_of(_setup(path=path), strict=True).setup.path == path

    @pytest.mark.parametrize(
        "source",
        ["tenant_id", "setting:missing", "setting:", "webhook_key", 5, "SETTING:sourceBucket"],
    )
    def test_a_value_names_a_known_fact_or_a_declared_setting(self, source):
        _refused(_setup(values=[{"name": "v", "from": source}]), "setup.values")

    @pytest.mark.parametrize(
        "source",
        [
            "aws_account_id",
            "aws_region",
            "role_name",
            "role_arn",
            "endpoint_url",
            "connector_short_id",
            "oidc_issuer_url",
            "setting:projectId",
        ],
    )
    def test_every_fact_in_the_closed_list_is_accepted(self, source):
        d = declaration_of(_setup(values=[{"name": "v", "from": source}]), strict=True)
        assert d.setup.values[0].source == source

    def test_a_secret_comes_only_from_the_webhook_key(self):
        _refused(_setup(secrets=[{"name": "s", "from": "role_arn"}]), "setup.secrets")

    def test_a_secret_needs_a_key_the_connector_has(self):
        template = _setup()
        template["capabilities"] = ["poll", "setup"]
        _refused(template, "no key of its own")

    def test_a_secret_is_refused_when_keys_live_on_an_integration(self):
        template = _setup()
        template["parameters"] = [
            *template["parameters"],
            {"name": "integ", "type": "integration_reference", "label": "i"},
        ]
        template["webhook"] = {"profile": "box", "signing_keys_from": "integ"}
        _refused(template, "no key of its own")

    def test_names_are_unique_across_values_secrets_and_pack(self):
        _refused(_setup(secrets=[{"name": "aws_account_id", "from": "webhook_key"}]), "used twice")
        _refused(_setup(pack="eventKey"), "setup.pack")

    def test_a_pack_needs_a_value(self):
        _refused(_setup(values=[], pack="p"), "setup.pack")

    def test_bad_names_are_refused(self):
        _refused(_setup(values=[{"name": "1x", "from": "aws_region"}]), "setup.values")
        _refused(_setup(pack="a-b"), "setup.pack")

    @pytest.mark.parametrize(
        "outputs", [["missing"], "clientId", [3], ["clientId", "clientId"], ["clientId", "nope"]]
    )
    def test_an_output_must_be_a_declared_setting(self, outputs):
        _refused(_setup(outputs=outputs), "setup.outputs")

    def test_unknown_keys_are_refused(self):
        _refused(_setup(extra=1), "unknown keys")
        _refused(_setup(values=[{"name": "v", "from": "aws_region", "x": 1}]), "unknown keys")

    def test_a_minimal_block_is_accepted(self):
        d = declaration_of(
            _template(setup={"kind": "file", "path": "customer"}, capabilities=["setup"]),
            strict=True,
        )
        assert d.setup.values == () and d.setup.secrets == () and d.setup.outputs == ()
        assert d.setup.pack is None
        assert "pack" not in d.as_wire()["setup"]


class TestS3StorageShape:
    def test_a_landing_bucket_type_has_s3_storage(self):
        assert has_s3_storage_shape(declaration_of(_TEMPLATE, strict=True))

    def test_a_type_with_the_bucket_setting_has_s3_storage(self):
        d = declaration_of(
            {
                "parameters": [{"name": "bucketName", **_TEXT}],
                "capabilities": [],
            }
        )
        assert has_s3_storage_shape(d)

    def test_other_types_do_not(self):
        d = declaration_of(
            _template(landing_bucket=None, source_storage=None, setup=None, capabilities=["poll"])
        )
        assert d.declared and not has_s3_storage_shape(d)
        assert not has_s3_storage_shape(declaration_of(None))


class TestVersionPolicyRefusal:
    s3 = declaration_of({"parameters": [{"name": "bucketName", **_TEXT}], "capabilities": []})
    landing = declaration_of(_TEMPLATE, strict=True)
    other = declaration_of({"parameters": [], "capabilities": []})

    def test_nothing_asked_is_never_refused(self):
        for d in (self.s3, self.landing, self.other):
            assert version_policy_refusal(d) is None

    def test_a_customer_s3_connector_may_set_both(self):
        assert (
            version_policy_refusal(self.s3, version_retention={"x": 1}, import_history=True) is None
        )

    def test_a_landing_connector_may_set_retention_not_import_history(self):
        assert version_policy_refusal(self.landing, version_retention={"x": 1}) is None
        assert "importHistory" in version_policy_refusal(self.landing, import_history=True)

    def test_a_type_without_s3_storage_is_refused(self):
        assert version_policy_refusal(self.other, version_retention={"x": 1})
        assert version_policy_refusal(self.other, import_history=False)
