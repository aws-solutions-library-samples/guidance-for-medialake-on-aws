"""Adapter factories for the Templates Service API routes.

Centralizes construction of the infra adapters (DynamoDB repository, S3 artifact
store, OpenSearch search gateway) and the publish pipeline so the route modules
stay thin. Routes call these as ``deps.repo()`` / ``deps.search()`` at request
time (not at import time) so Lambda cold starts complete before any first-use
network call, and so tests can monkeypatch a single seam (e.g. swap
``deps.search`` for a fake-OpenSearch-backed gateway).

"""

from __future__ import annotations

import os

from infra.artifact_store import S3ArtifactStore
from infra.imports_repository import ImportsRepository
from infra.installation_planner import InstallationPlanner
from infra.installations_repository import InstallationsRepository
from infra.publisher import Publisher
from infra.repositories import TemplatesRepository
from infra.search_gateway import TemplatesSearchGateway


def repo() -> TemplatesRepository:
    """DynamoDB single-table repository bound to the configured table."""
    return TemplatesRepository(os.environ["TEMPLATES_TABLE_NAME"])


def imports_repo() -> ImportsRepository:
    """Import-jobs repository — a separate table from the catalog."""
    return ImportsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


def artifact_store() -> S3ArtifactStore:
    """S3 artifact store bound to the configured artifacts bucket."""
    return S3ArtifactStore(os.environ["TEMPLATES_ARTIFACTS_BUCKET"])


def search() -> TemplatesSearchGateway:
    """OpenSearch gateway over the ``ml-templates`` read model."""
    return TemplatesSearchGateway(
        index_name=os.environ.get("TEMPLATES_SEARCH_INDEX", "ml-templates")
    )


def publisher() -> Publisher:
    """Publish pipeline wired from the infra adapters (shared with the seeder/worker)."""
    return Publisher(repo(), artifact_store(), search())


def installations_repo() -> InstallationsRepository:
    """Installations and shared installed resources — on the imports table."""
    return InstallationsRepository(os.environ["TEMPLATE_IMPORTS_TABLE_NAME"])


def installation_planner() -> InstallationPlanner:
    """The one planner for install, upgrade and uninstall."""
    from infra.destinations import DestinationClient  # noqa: PLC0415 — keeps cold start lean

    return InstallationPlanner(
        catalog=repo(),
        imports=imports_repo(),
        installations=installations_repo(),
        artifacts=artifact_store(),
        destinations=DestinationClient(),
    )
