"""The key templates must be the *only* place a key is spelled.

V1 had ``SK_*``/``GSI*`` templates in ``infra/constants.py`` that nothing
imported: the repository re-implemented each one as an f-string at the call site,
so the module read as a single source of truth while being a dead one. The two
copies then drifted with nothing to notice, because no test compared them and
neither was wrong on its own.

This suite closes that by construction rather than by convention. It parses the
repository's AST and fails if a key is built from a literal there, and it fails
if a V2 template exists in ``infra/constants`` that the repository never
imports — the two ways the drift can come back.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from infra import constants as constants_module

_SRC = Path(__file__).resolve().parents[3] / "src" / "schema"
_REPOSITORY_PATH = _SRC / "infra" / "record_repository.py"
_CONSTANTS_PATH = _SRC / "infra" / "constants.py"

#: Any literal carrying a key separator. ``TENANT#``, ``BLOCK#``, ``STATUS#`` and
#: friends all match; ``:pk`` placeholders, ``#s`` expression-attribute names and
#: prose in docstrings do not.
_KEY_SHAPED = re.compile(r"[A-Z]{2,}#")

#: The V2 template names. Every one must be imported by the repository — a
#: template nothing imports is exactly the V1 failure this story fixes.
_TEMPLATE_PREFIXES = ("SK_", "GSI1PK_", "GSI1SK_", "GSI2PK_", "GSI2SK_", "GSI1_NAME_")

#: V1 templates, kept out of the "must be imported" set. They belonged to
#: ``infra/repositories.py``; ``SK_MIGRATION`` left the set with the V1 migration
#: subsystem and the rest with ``SchemaRepository`` itself.
#: Empty: the legacy V1 key templates were deleted with ``SchemaRepository`` (spec), so every template in the module must be imported. Kept as
#: a name so a future exemption has to be added deliberately.
_V1_TEMPLATE_NAMES: frozenset[str] = frozenset()


@pytest.fixture(scope="module")
def repository_tree() -> ast.Module:
    return ast.parse(_REPOSITORY_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def imported_names(repository_tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(repository_tree):
        if isinstance(node, ast.ImportFrom) and node.module == "infra.constants":
            names.update(alias.name for alias in node.names)
    return names


def _docstring_nodes(tree: ast.Module) -> set[int]:
    """The ``id()`` of every docstring constant, so prose is exempt.

    Docstrings in this repository explain the key model at length and quote key
    shapes while doing it — which is the point. Only *executable* literals are
    the concern.
    """
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = getattr(node, "body", [])
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                ids.add(id(body[0].value))
    return ids


def test_the_repository_builds_no_key_from_a_literal(repository_tree: ast.Module) -> None:
    exempt = _docstring_nodes(repository_tree)
    offenders: list[str] = []
    for node in ast.walk(repository_tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in exempt
            and _KEY_SHAPED.search(node.value)
        ):
            offenders.append(f"line {node.lineno}: {node.value!r}")
    assert not offenders, (
        "record_repository.py spells a key fragment inline:\n  "
        + "\n  ".join(offenders)
        + "\nEvery key comes from a template in infra/constants.py — an "
        "inline copy is how the V1 templates became dead strings."
    )


def test_the_repository_builds_no_key_from_an_fstring(repository_tree: ast.Module) -> None:
    """A separator inside an f-string is still a second copy of the key model."""
    exempt = _docstring_nodes(repository_tree)
    offenders: list[str] = []
    for node in ast.walk(repository_tree):
        if not isinstance(node, ast.JoinedStr):
            continue
        for part in node.values:
            if (
                isinstance(part, ast.Constant)
                and isinstance(part.value, str)
                and id(part) not in exempt
                and "#" in part.value
            ):
                offenders.append(f"line {node.lineno}: f-string fragment {part.value!r}")
    assert not offenders, "\n".join(offenders)


def test_every_v2_template_is_imported_by_the_repository(imported_names: set[str]) -> None:
    declared = {
        name
        for name in dir(constants_module)
        if name.startswith(_TEMPLATE_PREFIXES) and name not in _V1_TEMPLATE_NAMES
    }
    unused = sorted(declared - imported_names)
    assert not unused, (
        f"These V2 key templates are declared but never imported: {unused}. A "
        "template nothing imports is a dead string — exactly the V1 state story "
        "1.7 exists to end. Either use it or delete it."
    )


def test_the_v1_template_exemptions_all_still_exist(imported_names: set[str]) -> None:
    """A stale exemption would silently excuse a new template from the rule."""
    legacy = ("SK_SCHEMA", "SK_VERSION", "GSI2SK_VERSION", "SK_SCHEMA_ID_LOOKUP")
    assert not [name for name in legacy if hasattr(constants_module, name)], (
        "a legacy V1 key template is back in infra/constants.py"
    )
    for name in sorted(_V1_TEMPLATE_NAMES):
        assert hasattr(constants_module, name), (
            f"{name} is exempted as a V1 template but no longer exists. Remove the "
            "exemption — otherwise a future template with that name is unchecked."
        )


def test_the_tenant_partition_key_goes_through_the_shared_helper(
    repository_tree: ast.Module,
) -> None:
    """AGENTS.md invariant 11: never hand-concatenate ``TENANT#``.

    Asserted on the AST rather than on behaviour because the failure mode is a
    cross-tenant write, which a passing unit test does not reveal.

    **The rule is "the prefix is spelled in one place", not "called once".** It was originally
    written as an exact count of one, which was accurate while ``_tenant_pk`` was the only
    helper that needed it. Reading a tenant id back OUT of a stored ``PK`` needs the same
    prefix — a merged listing spans the caller's partition and ``TENANT#SYSTEM``, so the owner
    has to be read off each row rather than assumed — and ``_tenant_of_pk`` does that through
    ``build_tenant_pk("")`` precisely so the prefix still is not spelled twice.

    So the assertion is on WHERE the calls are. A count would have forced the inverse helper to
    hardcode ``"TENANT#"`` to keep a test green, which is the exact thing the rule forbids.
    """
    source = _REPOSITORY_PATH.read_text(encoding="utf-8")
    assert "build_tenant_pk" in source

    #: The only functions permitted to spell the tenant prefix: the forward direction and its
    #: inverse. Anything else building a PK must go through ``_tenant_pk``.
    permitted_callers = {"_tenant_pk", "_tenant_of_pk"}

    enclosing: dict[int, str] = {}
    for node in ast.walk(repository_tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for child in ast.walk(node):
                enclosing.setdefault(id(child), node.name)

    offenders = sorted(
        {
            enclosing.get(id(node), "<module level>")
            for node in ast.walk(repository_tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "build_tenant_pk"
        }
        - permitted_callers
    )
    assert not offenders, (
        f"build_tenant_pk is called from {offenders}; the tenant prefix must be spelled only "
        f"inside {sorted(permitted_callers)} so a cross-tenant key is never one typo away."
    )
    # And no string LITERAL in the code spells the prefix. Checked on the AST rather than on
    # the file text because this module's own docstrings quote ``TENANT#`` while explaining the
    # rule — a substring search flags the explanation and not the violation.
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(repository_tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
        and isinstance(node.body[0].value.value, str)
    }
    literals = [
        node.value
        for node in ast.walk(repository_tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and "TENANT#" in node.value
        and id(node) not in docstrings
    ]
    assert not literals, (
        f"record_repository spells the tenant prefix in a string literal: {literals}. Build it "
        "with build_tenant_pk and parse it with _tenant_of_pk."
    )


def test_the_constants_module_documents_why_the_templates_must_be_imported() -> None:
    """The rule is only followable if the reason is written where it is broken.

    A future contributor adding a template will read this file, not this test.
    """
    text = _CONSTANTS_PATH.read_text(encoding="utf-8")
    assert "dead strings" in text
    assert "record_repository.py" in text


# ---------------------------------------------------------------------------
# System-catalog visibility is opt-IN per method, which is how four holes shipped
# ---------------------------------------------------------------------------

#: Catalog reads that address ONE partition deliberately, each with the reason.
#:
#: An allowlist rather than a convention, because the convention is what failed. The V2 catalog
#: lives once in the ``SYSTEM`` partition and every read has to opt into seeing it, so a read
#: someone forgot is silent: it answers "nothing here", which is indistinguishable from an empty
#: catalog. Four shipped that way and each was found by using the product, not by the suite —
#: mounts invisible on nine profiles, the compiler refusing its own artifact, a block's majors
#: reported as zero, and a block's config quietly reported as platform defaults.
#:
#: So the default is inverted here: a catalog read is assumed to need the merge, and anything that
#: does not must say why. Adding a read without either makes this test fail.
_TENANT_ONLY_BY_DESIGN: dict[str, str] = {
    # The parent record decides the partition; these take the OWNER's tenant explicitly, and
    # `get_profile` / `list_profiles` are what resolve it. A fallback here would let a tenant
    # profile borrow the platform's mounts.
    "get_mount": "caller passes the owning tenant, resolved by get_profile",
    "list_mounts": "caller passes the owning tenant, resolved by get_profile",
    # Per-tenant by definition: a rollout row records what happened IN one tenant, and a
    # dependency edge is between records that tenant can see. Merging would report the platform's
    # rollout as the tenant's.
    "list_dependents": "rollout and dependency rows are per-tenant facts, not catalog records",
    # Reads one partition on purpose, and must not fall back — it is the platform-ownership half
    # of `claim_namespace`'s guard, and a fallback would make that guard circular.
    "_namespace_claim_in": "the platform-ownership probe; a fallback would make the guard circular",
    # The single-partition half of `get_block_by_namespace`, which IS merge-aware. Same shape as
    # `_namespace_claim_in`: the helper reads one partition so its caller can order two.
    "_block_by_namespace_in": "the single-partition half of the merge-aware get_block_by_namespace",
}

#: The helpers that MAKE a read merge-aware.
_MERGE_HELPERS = frozenset(
    {
        "_get_with_system_fallback",
        "_list_with_system",
        "_query_prefix_with_system_fallback",
    }
)

#: A method may also roll its own two-partition read, which is spelled by naming the sentinel.
#:
#: Accepted rather than banned because three reads legitimately need more than the helpers give:
#: ``get_profile`` must remember WHICH partition answered so it can attach that partition's mounts,
#: ``list_blocks`` must apply the caller's status filter to the system side too, and
#: ``get_namespace_claim`` is the merged half of a pair whose other half must not fall back. What
#: the check enforces is that the sentinel appears at all — a read that mentions neither it nor a
#: helper cannot be seeing the catalog.
_SENTINEL = "SYSTEM_TENANT_ID"


def _read_methods(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    """Every ``get_*`` / ``list_*`` method on the repository class, by name.

    Plus the two private single-partition probes, named explicitly. Neither is spelled
    ``get_``/``list_``, and both are exactly the shape this test exists to catch, so leaving
    them out of the walk would mean their allowlist entries excused nothing.
    """
    probes = ("_namespace_claim_in", "_block_by_namespace_in")
    found: dict[str, ast.FunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "RecordRepository":
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef) and (
                    item.name.startswith(("get_", "list_")) or item.name in probes
                ):
                    found[item.name] = item
    return found


def _calls_within(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Attribute):
                names.add(func.attr)
            elif isinstance(func, ast.Name):
                names.add(func.id)
    return names


def test_every_catalog_read_is_merge_aware_or_says_why_not(repository_tree: ast.Module) -> None:
    """A read that forgot the system catalog answers "nothing here", which reads as an empty
    catalog rather than as a bug. Four of those shipped; this makes the fifth a test failure."""
    methods = _read_methods(repository_tree)
    assert methods, "found no repository read methods — the AST walk is wrong, not the code"

    offenders = sorted(
        name
        for name, node in methods.items()
        if name not in _TENANT_ONLY_BY_DESIGN
        and not (_calls_within(node) & _MERGE_HELPERS)
        and _SENTINEL not in ast.dump(node)
    )
    assert not offenders, (
        f"These catalog reads see only the caller's partition: {offenders}. Route them through "
        f"one of {sorted(_MERGE_HELPERS)}, or add them to _TENANT_ONLY_BY_DESIGN with the reason. "
        "A read that silently misses the seeded catalog answers 'nothing here'."
    )


def test_the_tenant_only_allowlist_cannot_rot(repository_tree: ast.Module) -> None:
    """A stale exemption would excuse a method that no longer exists, and — worse — would keep
    excusing a NEW method that happened to reuse the name."""
    methods = _read_methods(repository_tree)
    stale = sorted(set(_TENANT_ONLY_BY_DESIGN) - set(methods))
    assert not stale, f"_TENANT_ONLY_BY_DESIGN exempts methods that no longer exist: {stale}"


def test_a_namespace_claim_checks_the_platform_partition(repository_tree: ast.Module) -> None:
    """The claim row's key includes the tenant, so its conditional put constrains one partition.
    Without an explicit platform check a tenant claims a namespace the platform owns, and two
    blocks then generate into one ``metadata.{namespace}.*`` path in a shared index."""
    methods = {
        node.name: node
        for node in ast.walk(repository_tree)
        if isinstance(node, ast.FunctionDef) and node.name == "claim_namespace"
    }
    claim = methods.get("claim_namespace")
    assert claim is not None, "claim_namespace is gone; the namespace guard moved without a test"
    assert "_namespace_claim_in" in _calls_within(claim), (
        "claim_namespace no longer probes the platform partition. Its conditional put only "
        "constrains the caller's own, so a tenant can claim a platform-owned namespace."
    )
