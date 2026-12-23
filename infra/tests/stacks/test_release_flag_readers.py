"""Every function that can read a release flag is wired to read one.

A platform function reads a release flag with ``shared_utilities.release_flags``: a signed
call to the Config service. Two things have to be true of the function before that call
can work, and neither is in the function's own code:

* it has the API address, ``PLATFORM_API_BASE_URL``;
* its role is bound to ``release-flags-reader``, the identity the call is made as.

A function missing either answers every flag's catalog default and says nothing to its
caller. Both used to be per-stack choices, so most functions had neither. They are now
given from one place each (``hand_out_api_address`` and ``ServiceIdentity``), and this
check reads the synthesized app to hold every function to them, so a new stack, a new
shared role or a new search category cannot quietly fall out.

Which functions: the ones that carry the shared-utilities layer (the reader lives there),
in a stack that deploys after the API. A stack that deploys before the API cannot be
given the address (``ServiceIdentity.NO_RELEASE_FLAG_READERS`` says why).

The synth is the default one, a public deployment. A private deployment hands out no
address by itself (``tests/constructs/test_platform_api_address.py``).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from aws_cdk import assertions

from constants import EnvVars, ServiceIdentity, SSMPaths
from tests._app_synth import shared_app_assembly
from tests.stacks.test_service_registry_identity import _registry

REPO = Path(__file__).resolve().parents[3]
READER = ServiceIdentity.RELEASE_FLAGS_READER
ADDRESS = EnvVars.PLATFORM_API_BASE_URL
TAG = ServiceIdentity.SERVICE_IDS_TAG

#: The tail of the SSM path the API stack writes its address to, whatever the prefix.
_ADDRESS_PATH_TAIL = SSMPaths.api_gateway_rest_api_endpoint("P", "E").removeprefix("/P/E")
#: The SSM path of a search category role, whatever the prefix; group 1 is the category.
_CATEGORY_ROLE_PATH = re.compile(
    "^"
    + re.escape(SSMPaths.opensearch_category_role_arn("P", "E", "CATEGORY"))
    .replace("/P/E/", "/[^/]+/[^/]+/")
    .replace("CATEGORY", "(.+)")
    + "$"
)


@dataclass(frozen=True)
class _Function:
    stack: str
    name: str
    has_address: bool
    #: The service ids its role carries; ``None`` when the role could not be followed.
    role_ids: frozenset[str] | None
    role: str

    @property
    def label(self) -> str:
        return f"{self.stack}/{self.name}"


def _tags(role: dict) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in role.get("Properties", {}).get("Tags", [])}


def _ids(role: dict) -> frozenset[str]:
    return frozenset(_tags(role).get(TAG, "").split())


class _App:
    """The synthesized app: its stacks, which deploy after the API, and their functions."""

    def __init__(self, assembly: Path) -> None:
        self._assembly = assembly
        manifest = json.loads((assembly / "manifest.json").read_text(encoding="utf-8"))
        self._artifacts = {
            name: artifact
            for name, artifact in manifest["artifacts"].items()
            if artifact["type"] == "aws:cloudformation:stack"
        }
        self.templates = {
            name: self._load(artifact["properties"]["templateFile"])
            for name, artifact in self._artifacts.items()
        }
        self.api_stack = self._address_writer()
        self.published_roles = self._published_roles()
        self.category_roles = self._category_roles()

    def _load(self, file_name: str) -> dict:
        return json.loads((self._assembly / file_name).read_text(encoding="utf-8"))

    def _address_writer(self) -> str:
        writers = [
            name
            for name, template in self.templates.items()
            for resource in template.get("Resources", {}).values()
            if resource["Type"] == "AWS::SSM::Parameter"
            and str(resource["Properties"].get("Name", "")).endswith(_ADDRESS_PATH_TAIL)
        ]
        assert len(writers) == 1, f"expected one stack to write the API address: {writers}"
        return writers[0]

    def _upstream(self, stack: str) -> set[str]:
        seen: set[str] = set()
        todo = [stack]
        while todo:
            for dependency in self._artifacts.get(todo.pop(), {}).get("dependencies", []):
                if dependency not in seen:
                    seen.add(dependency)
                    todo.append(dependency)
        return seen

    def after_the_api(self) -> list[str]:
        return sorted(name for name in self._artifacts if self.api_stack in self._upstream(name))

    def before_the_api(self) -> list[str]:
        return sorted(set(self._artifacts) - set(self.after_the_api()))

    def _published_roles(self) -> dict[str, dict]:
        """SSM path to the role whose ARN a stack publishes there.

        How a role defined in one stack runs functions of another: the search category
        roles and the Neptune roles are defined in the data plane, and the stack that
        uses one reads its ARN from the parameter.
        """
        found: dict[str, dict] = {}
        for template in self.templates.values():
            resources = template.get("Resources", {})
            for resource in resources.values():
                if resource["Type"] != "AWS::SSM::Parameter":
                    continue
                value = resource["Properties"].get("Value")
                if not (isinstance(value, dict) and "Fn::GetAtt" in value):
                    continue
                target = resources.get(value["Fn::GetAtt"][0], {})
                if target.get("Type") == "AWS::IAM::Role":
                    found[str(resource["Properties"].get("Name", ""))] = target
        return found

    def _category_roles(self) -> dict[str, dict]:
        """Search category name to its role."""
        return {
            match.group(1): role
            for path, role in self.published_roles.items()
            if (match := _CATEGORY_ROLE_PATH.match(path))
        }

    def _templates_of(self, stack: str) -> list[dict]:
        """A stack's own template and those of the stacks nested in it."""
        found = [self.templates[stack]]
        for template in found:
            for resource in template.get("Resources", {}).values():
                path = resource.get("Metadata", {}).get("aws:asset:path")
                if resource["Type"] == "AWS::CloudFormation::Stack" and path:
                    found.append(self._load(path))
        return found

    def _role_ids(self, template: dict, role: object) -> frozenset[str] | None:
        resources = template.get("Resources", {})
        if isinstance(role, dict) and "Fn::GetAtt" in role:
            target = resources.get(role["Fn::GetAtt"][0])
            return _ids(target) if target and target["Type"] == "AWS::IAM::Role" else None
        # A role another stack defines: its ARN is read from the parameter that stack
        # publishes, and the role itself (with its tags) is defined there.
        for name in re.findall(r'"Ref": "([^"]+)"', json.dumps(role)):
            path = str(template.get("Parameters", {}).get(name, {}).get("Default", ""))
            if path in self.published_roles:
                return _ids(self.published_roles[path])
        return None

    def reader_functions(self, stack: str) -> list[_Function]:
        """The stack's functions that carry the shared-utilities layer."""
        found = []
        for template in self._templates_of(stack):
            for name, resource in template.get("Resources", {}).items():
                if resource["Type"] != "AWS::Lambda::Function":
                    continue
                properties = resource["Properties"]
                layers = json.dumps(properties.get("Layers", [])).lower().replace("-", "")
                if "sharedutilities" not in layers:
                    continue
                role = properties.get("Role")
                variables = properties.get("Environment", {}).get("Variables", {})
                found.append(
                    _Function(
                        stack=stack,
                        name=name,
                        has_address=ADDRESS in variables,
                        role_ids=self._role_ids(template, role),
                        role=json.dumps(role)[:200],
                    )
                )
        return found

    def roles(self, stack: str) -> dict[str, dict]:
        return {
            name: resource
            for template in self._templates_of(stack)
            for name, resource in template.get("Resources", {}).items()
            if resource["Type"] == "AWS::IAM::Role"
        }


@pytest.fixture(scope="module")
def app() -> _App:
    return _App(shared_app_assembly())


@pytest.fixture(scope="module")
def readers(app) -> list[_Function]:
    return [fn for stack in app.after_the_api() for fn in app.reader_functions(stack)]


def test_the_scan_sees_the_app(app, readers):
    """Guards the guard: a scan that found nothing would pass everything below."""
    assert len(app.after_the_api()) >= 30
    assert len(readers) >= 200
    assert len(app.category_roles) >= 25
    assert any(fn.stack.endswith("TenantsServiceStack") for fn in readers)
    assert any(fn.stack.endswith("AuditServiceStack") for fn in readers)


def test_every_reader_function_has_the_api_address(readers):
    missing = sorted(fn.label for fn in readers if not fn.has_address)
    assert not missing, (
        f"{len(missing)} function(s) carry the release flag reader but have no {ADDRESS}, "
        f"so every flag they read is its catalog default: {missing}"
    )


def test_every_reader_function_runs_as_a_role_that_can_be_followed(readers):
    """A role this check cannot follow is one it cannot vouch for: teach the check."""
    unknown = sorted(f"{fn.label}: {fn.role}" for fn in readers if fn.role_ids is None)
    assert not unknown, f"cannot tell which role these functions run as: {unknown}"


def test_every_reader_function_runs_as_the_release_flags_reader(readers):
    unbound = sorted(
        fn.label for fn in readers if fn.role_ids is not None and READER not in fn.role_ids
    )
    assert not unbound, (
        f"{len(unbound)} function(s) carry the release flag reader but run as a role that "
        f"is not bound to '{READER}', so the authorizer answers their flag read with 401: "
        f"{unbound}"
    )


def test_every_search_category_role_is_bound_to_the_reader(app):
    """These roles are defined in the data plane and run other stacks' functions."""
    unbound = sorted(name for name, role in app.category_roles.items() if READER not in _ids(role))
    assert not unbound, f"search category roles not bound to '{READER}': {unbound}"


def test_a_stack_that_deploys_before_the_api_binds_nothing_else(app):
    """Such a stack cannot be given the address, so the identity would only be unused
    reach. The roles it publishes for other stacks are the exception (the search
    category roles, the Neptune roles): they run functions that deploy after the API."""
    published = [json.dumps(role, sort_keys=True) for role in app.published_roles.values()]
    bound = sorted(
        f"{stack}/{name}"
        for stack in app.before_the_api()
        for name, role in app.roles(stack).items()
        if READER in _ids(role) and json.dumps(role, sort_keys=True) not in published
    )
    assert not bound, f"roles bound to '{READER}' in stacks that deploy before the API: {bound}"


def test_the_stacks_that_cannot_read_flags_are_real_and_hold_no_identity():
    for name, reason in ServiceIdentity.NO_RELEASE_FLAG_READERS.items():
        assert reason.strip(), name
        assert name not in ServiceIdentity.BY_STACK, name
        assert ServiceIdentity.ids_for_stack(name) == (), name
        assert not ServiceIdentity.reads_release_flags(name), name
        sources = list((REPO / "infra" / "stacks").glob("*.py"))
        defined = [p for p in sources if re.search(rf"^class {name}\(", p.read_text(), re.M)]
        assert defined, f"{name} is not a stack class under infra/stacks: remove it"


def test_a_stack_gets_the_reader_beside_its_own_identities():
    assert ServiceIdentity.ids_for_stack("TenantsServiceStack") == (READER,)
    assert set(ServiceIdentity.ids_for_stack("CollectionsServiceStack")) == {
        "collections-service",
        READER,
    }
    # A stack nobody has heard of yet reads flags too: only the listed ones do not.
    assert ServiceIdentity.ids_for_stack("SomeNewServiceStack") == (READER,)
    assert ServiceIdentity.reads_release_flags("SomeNewServiceStack")


def test_a_search_category_gets_the_reader_beside_its_stack_identities():
    assert set(ServiceIdentity.ids_for_category("search")) == {"search-service", READER}
    # A category mapped to no stack acted as nothing. It still acts as no service.
    assert "vectors" not in ServiceIdentity.BY_OPENSEARCH_CATEGORY
    assert ServiceIdentity.ids_for_category("vectors") == (READER,)


def test_a_role_bound_narrower_than_its_stack_keeps_the_reader():
    assert set(ServiceIdentity.ids_for_role("MediaApiFn")) == {"media-service", READER}


def test_a_shared_data_plane_role_acts_as_the_reader_and_no_service():
    assert ServiceIdentity.ids_for_shared_role() == (READER,)


def test_every_tag_value_fits_an_iam_tag():
    """IAM refuses a tag value over 256 characters, and the deploy with it."""
    values = [
        *(ServiceIdentity.ids_for_stack(name) for name in ServiceIdentity.BY_STACK),
        *(
            ServiceIdentity.ids_for_category(name)
            for name in ServiceIdentity.BY_OPENSEARCH_CATEGORY
        ),
        *(ServiceIdentity.ids_for_role(name) for name in ServiceIdentity.BY_ROLE),
    ]
    assert values
    for ids in values:
        assert len(ServiceIdentity.tag_value(ids)) <= 256, ids


def test_the_reader_identity_is_seeded_with_an_empty_ceiling(app):
    """The identity is bound to nearly every role, so it must hold no capability at all.
    The authorizer then lets it call the flag read and nothing else."""
    registry = _registry(assertions.Template.from_json(app.templates[app.api_stack]))
    assert READER in registry, f"no SERVICE#{READER} record is seeded"
    assert registry[READER] == []


def test_the_three_spellings_of_the_reader_identity_agree():
    """The deploy binds roles to it, the reader names it, the authorizer limits it. None
    of the three can import another, so the name is written three times."""
    spellings = {
        "infra/constants/_services/service_identity.py": READER,
    }
    for rel in (
        "layers/shared-utilities/python/shared_utilities/release_flags.py",
        "backend/src/auth/custom_authorizer/route_permissions.py",
    ):
        match = re.search(
            r'^RELEASE_FLAGS_READER_SERVICE = "([^"]+)"$',
            (REPO / rel).read_text(encoding="utf-8"),
            re.M,
        )
        assert match, f"{rel} does not define RELEASE_FLAGS_READER_SERVICE"
        spellings[rel] = match.group(1)
    assert len(set(spellings.values())) == 1, spellings
