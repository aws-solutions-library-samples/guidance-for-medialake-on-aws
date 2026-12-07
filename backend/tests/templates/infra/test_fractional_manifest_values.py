"""A fractional number anywhere in a manifest must not abort the seed.

The failure this pins:

    <prefix>-<env>-PipelineHydrationStack failed: 3 shipped manifest(s) failed to publish:
    ...: Float types are not supported. Use Decimal types instead.; ...

The cause was one declared variable: a sampling RATE whose validation carried
``minimum: 0.1``. boto3 refuses Python floats and raises on the FIRST one it meets,
arbitrarily deep inside a list of maps, so a single fractional value took down the whole
hydration stack — and the message names no field, no variable and no path, which is why
three templates failed together with nothing to point at.

``variables`` is free-form author JSON on the standalone release record.
``put_internal_template_version`` already passed its item through ``floats_to_decimal``
with a comment saying exactly why ("`variables` and `dependencies` are free-form author
JSON copied from the draft, so they can carry the same floats the body does"), while
``put_standalone_release`` had identical exposure and did not.

``put_package_release`` is deliberately NOT changed: ``PackageRelease`` declares no
``variables`` and its only numeric fields are ``dict[str, int]``, so it has no float path
to protect. Converting it anyway would be a defensive edit with nothing behind it.

The practical consequence was a capability limit that looked like a modelling choice: a
template author could not express a fractional bound anywhere, so a rate variable had to
be a whole number.
"""

from __future__ import annotations

from decimal import Decimal

from .test_publisher import harness  # noqa: F401


def _fractional_variables() -> list[dict]:
    """A rate variable with fractional bounds — the shape that broke the deploy."""
    return [
        {
            "name": "frame_fps",
            "type": "number",
            "required": False,
            "default": 1,
            "validation": {"minimum": 0.1, "maximum": 10},
        }
    ]


class TestStandaloneRelease:
    def test_a_fractional_validation_bound_is_stored(self, harness) -> None:  # noqa: F811
        from templates.domain.models import StandaloneResourceRecord

        record = StandaloneResourceRecord(
            standalone_resource_id="face-appearances-video-pipeline",
            resource_version="1.2.0",
            kind="pipeline",
            name="Face Appearances — Video",
            content_type="application/json",
            checksum_sha256="a" * 64,
            snapshot_s3_key="templates/resources/x/releases/1.2.0/body.json",
            variables=_fractional_variables(),
        )

        harness.repo.put_standalone_release(record)

        stored = harness.repo.get_standalone_release("face-appearances-video-pipeline", "1.2.0")
        assert stored is not None
        # `variables` round-trips as typed VariableDecl models, so the bound is reached by
        # attribute; the read side converts the stored Decimal back to a number.
        bound = stored.variables[0].validation["minimum"]
        assert float(bound) == 0.1

    def test_the_raw_item_carries_a_decimal_not_a_float(self, harness) -> None:  # noqa: F811
        """The property boto3 actually enforces, asserted on the stored item.

        Checking only the round trip would pass even if the write happened to accept a
        float, which is the thing that cannot happen.
        """
        from templates.domain.models import StandaloneResourceRecord

        harness.repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="p",
                resource_version="1.2.0",
                kind="pipeline",
                name="P",
                content_type="application/json",
                checksum_sha256="b" * 64,
                snapshot_s3_key="k",
                variables=_fractional_variables(),
            )
        )
        item = harness.repo.table.get_item(
            Key={"PK": "TENANT#SYSTEM", "SK": "RESOURCE#p#RELEASE#1.2.0"}
        )["Item"]
        assert isinstance(item["variables"][0]["validation"]["minimum"], Decimal)
