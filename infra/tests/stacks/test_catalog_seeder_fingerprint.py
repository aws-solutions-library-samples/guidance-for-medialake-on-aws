"""The V2 catalog seeder's re-run trigger must be derived, not remembered.

The custom resource that fires the seeder carried a ``Version: "1"`` property with a comment calling
a bump "the correct habit". A habit is not a mechanism, and the first change to land proved it: the
seeder gained the namespace CLAIM that reserves each catalog namespace, the deploy went out green,
and nothing re-ran — ``Version`` was still ``"1"``, so CloudFormation sent no Update and the
platform's namespaces stayed unreserved on an already-seeded environment. The code was right,
deployed, and inert.

So the property is a fingerprint over the two files that decide what the seeder writes, and these
tests pin that it stays one.

"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.pipeline_hydration_stack import _CATALOG_INPUTS, _catalog_fingerprint
from stacks.schema_service_stack import SchemaServiceStack, SchemaServiceStackProps


@pytest.fixture(scope="module")
def template() -> Template:
    """The SchemaServiceStack, which is where the seeder Lambda and its grants live.

    The custom resource that FIRES the seeder is in the hydration stack; the function and its IAM
    are here, which is why the announcement grant is asserted against this template.
    """
    app = App()
    stack = SchemaServiceStack(
        app,
        "Schema-dev",
        props=SchemaServiceStackProps(
            environment="dev", resource_prefix="ml2", event_bus_name="ml2-dev-events"
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return Template.from_stack(stack)


class TestTheFingerprintCoversBothInputs:
    def test_it_hashes_the_catalog_content(self):
        """Adding a platform field must re-seed: every manifest and their loader are inputs."""
        names = {path.name for path in _CATALOG_INPUTS}
        assert {"catalog.py", "fields.json", "blocks.json", "profiles.json"} <= names

    def test_it_hashes_the_seeders_behaviour(self):
        """The half a catalog-only hash would miss, and the half that WAS missed: changing what the
        seeder writes must re-seed even when the catalog itself is untouched."""
        assert any(path.name == "handler.py" for path in _CATALOG_INPUTS)

    def test_both_inputs_exist(self):
        """A missing input is not hypothetical — the paths are relative and a package move breaks
        them silently unless something checks."""
        missing = [str(path) for path in _CATALOG_INPUTS if not path.is_file()]
        assert not missing, f"fingerprint inputs are missing: {missing}"


class TestTheFingerprintIsStableAndSensitive:
    def test_it_is_deterministic(self):
        """An unstable fingerprint would re-run the seeder on every deploy, which is harmless but
        makes the stack permanently dirty and hides a real catalog change in the noise."""
        assert _catalog_fingerprint() == _catalog_fingerprint()

    def test_it_is_the_sha256_of_the_inputs_concatenated(self):
        """Pinned so a future 'optimisation' to hash only paths, sizes or mtimes is a failure. An
        mtime-based hash changes on a fresh checkout and not on an edited file in place — exactly
        backwards."""
        expected = hashlib.sha256()
        for path in _CATALOG_INPUTS:
            expected.update(path.read_bytes())
        assert _catalog_fingerprint() == expected.hexdigest()

    def test_it_changes_when_an_input_changes(self, tmp_path, monkeypatch):
        before = _catalog_fingerprint()
        decoy = tmp_path / "handler.py"
        decoy.write_text("# a change to what the seeder writes\n")
        monkeypatch.setattr(
            "stacks.pipeline_hydration_stack._CATALOG_INPUTS",
            (*_CATALOG_INPUTS, decoy),
        )
        assert _catalog_fingerprint() != before

    def test_a_missing_input_raises_rather_than_hashing_to_a_constant(self, tmp_path, monkeypatch):
        """Silently fingerprinting nothing would freeze the resource at one value — the exact
        failure this function removes — and would do it quietly, at synth, on every deploy."""
        monkeypatch.setattr(
            "stacks.pipeline_hydration_stack._CATALOG_INPUTS",
            (tmp_path / "does-not-exist.py",),
        )
        with pytest.raises(FileNotFoundError) as exc:
            _catalog_fingerprint()
        assert "inert" in str(exc.value)


def test_the_resource_carries_no_hand_bumped_version():
    """The regression guard. A ``Version`` property alongside the fingerprint would reintroduce the
    ambiguity about which one is authoritative, and the answer would be "whichever someone
    remembered"."""
    source = (
        Path(__file__).parent.parent.parent / "stacks" / "pipeline_hydration_stack.py"
    ).read_text(encoding="utf-8")
    seeder_block = source.split("CatalogSeederCR", 1)[1][:600]
    assert "CatalogFingerprint" in seeder_block
    assert '"Version"' not in seeder_block, (
        "the V2 catalog seeder resource has a hand-bumped Version again; the fingerprint is the "
        "trigger, and two triggers means the weaker one decides"
    )


# ---------------------------------------------------------------------------
# The seeder must be able to ANNOUNCE, or the catalog it writes is inert
# ---------------------------------------------------------------------------


class TestTheSeederCanAnnounceItsMajors:
    """Writing the catalog records is not publishing them.

    ``BlockVersionPublished`` is the one signal that applies a namespace's physical mapping and
    opens a segment lane's eligibility, and both consumers were already wired to it. The seeder
    could not send it: it had ``EVENT_BUS_NAME`` (injected by ``LambdaFactory``) and no
    ``events:PutEvents`` grant, so every emit failed and the platform's own catalog was inert —
    namespaces absent from a ``dynamic: false`` mapping, and four segment lanes with no eligibility
    row so no segment could ever be indexed.
    """

    def test_the_seeder_may_put_events(self, template):
        statements = [
            statement
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
            if statement.get("Sid") == "CatalogSeederAnnouncePublishedMajors"
        ]
        assert statements, (
            "the V2 catalog seeder has no events:PutEvents grant, so its announcements fail "
            "silently and the seeded catalog is never mapped and never indexable"
        )
        assert statements[0]["Action"] == "events:PutEvents"

    def test_the_grant_is_scoped_to_one_bus(self, template):
        """Not `*`. The seeder announces to the platform bus and has no business on any other."""
        statement = next(
            s
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for s in policy["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "CatalogSeederAnnouncePublishedMajors"
        )
        resource = statement["Resource"]
        assert resource != "*"
        assert "event-bus" in json.dumps(resource)

    def test_the_partition_fence_still_holds(self, template):
        """The announcement grant must not have loosened the DynamoDB fence beside it."""
        statement = next(
            s
            for policy in template.find_resources("AWS::IAM::Policy").values()
            for s in policy["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") == "CatalogSeederSystemPartitionOnly"
        )
        leading = statement["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"]
        assert leading == ["TENANT#SYSTEM"]
