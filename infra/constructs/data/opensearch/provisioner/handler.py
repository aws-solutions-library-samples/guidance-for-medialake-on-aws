"""CloudFormation Custom Resource handler for OpenSearch provisioning."""

import logging
import os
import time
from collections import Counter

import boto3
from cluster_settings import apply_cluster_settings
from indices import (
    create_index_if_not_exists,
    create_rollover_index,
    ensure_aliases,
    index_body,
    verify_index_meta,
)
from ism_policies import create_or_update_ism_policy
from opensearchpy import OpenSearch, RequestsHttpConnection
from requests_aws4auth import AWS4Auth
from resilience import retry_with_backoff, wait_for_cluster_ready
from roles import upsert_fgac_role, upsert_role_mapping
from templates import create_or_update_index_template, template_body

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

#: Seconds held back from the Lambda's remaining time so the final attempt
#: always fits inside the invocation instead of being cut off by a hard
#: timeout (which would leave the CDK Provider framework waiting).
_DEADLINE_RESERVE_SECONDS = 30.0


def _compute_deadline(context) -> float:
    """Derive a ``time.monotonic()`` deadline from the Lambda context.

    All readiness polling and step retries share this single budget, so a
    slow domain warm-up eats into retry time rather than overrunning the
    function timeout (which would leave the Provider framework waiting on
    a response that never comes).
    """
    remaining_seconds = context.get_remaining_time_in_millis() / 1000.0
    budget = max(remaining_seconds - _DEADLINE_RESERVE_SECONDS, 30.0)
    return time.monotonic() + budget


def _get_client() -> OpenSearch:
    """Build an authenticated OpenSearch client from environment variables."""
    region = os.environ["OPENSEARCH_REGION"]
    endpoint = os.environ["OPENSEARCH_ENDPOINT"]
    credentials = boto3.Session().get_credentials()
    assert credentials is not None, "AWS credentials not available"
    frozen = credentials.get_frozen_credentials()
    auth = AWS4Auth(
        frozen.access_key,
        frozen.secret_key,
        region,
        "es",
        session_token=frozen.token,
    )
    return OpenSearch(
        hosts=[{"host": endpoint, "port": 443}],
        http_auth=auth,
        use_ssl=True,
        verify_certs=True,
        connection_class=RequestsHttpConnection,
        # Bound each request so a hung connection can't consume the whole
        # deadline budget; retries are handled by resilience.py, not the
        # transport (which would burn its attempts in milliseconds).
        timeout=30,
        max_retries=0,
        retry_on_timeout=False,
    )


def create_or_update(event, context):
    """Provision OpenSearch resources in strict dependency order.

    6-step orchestration:
      1. Persistent cluster settings (the auto_create_index exclusions, design.md 20.6 —
         first, because every later step and every runtime write depends on them)
      2. ISM policies (must exist before templates reference them)
      3. Index templates (must exist before rollover indexes are created)
      4. Rollover indexes with write + read aliases
      5. Regular indexes (existing behavior)
      6. FGAC roles and role mappings (existing behavior)

    The custom resource can fire while the freshly-created VPC domain is
    still bootstrapping (TCP connects, TLS handshake resets), so all steps
    are gated behind a cluster-readiness wait and wrapped in transient-error
    retries with exponential backoff. Application-level errors still fail
    fast — only transport-level failures are retried.
    """
    deadline = _compute_deadline(context)
    client = _get_client()
    props = event["ResourceProperties"]

    logger.info(
        "Provisioner starting: request=%s revision=%s endpoint=%s "
        "(%d cluster settings, %d ISM policies, %d templates, %d rollover indices, "
        "%d indices, %d FGAC categories)",
        event.get("RequestType", "?"),
        props.get("provisioner_revision", "?"),
        os.environ.get("OPENSEARCH_ENDPOINT", "?"),
        len(props.get("cluster_settings", {})),
        len(props.get("ism_policies", [])),
        len(props.get("templates", [])),
        len(props.get("rollover_indices", [])),
        len(props.get("indices", [])),
        len(props.get("categories", [])),
    )
    run_started = time.monotonic()

    # Readiness gate — closes the race between CloudFormation
    # marking the Domain CREATE_COMPLETE and the VPC endpoint actually
    # serving TLS. Everything below shares the same deadline budget.
    wait_for_cluster_ready(client, deadline=deadline)
    logger.info("Cluster ready after %.1fs", time.monotonic() - run_started)

    summary: dict[str, Counter] = {
        "cluster_settings": Counter(),
        "ism_policies": Counter(),
        "templates": Counter(),
        "rollover_indices": Counter(),
        "indices": Counter(),
        "index_geometry": Counter(),
        "aliases": Counter(),
        "fgac_roles": Counter(),
        "fgac_role_mappings": Counter(),
    }

    # Persistent cluster settings (design.md 20.6).
    #
    # Before everything else: these are the `action.auto_create_index` exclusions, and
    # until they are live a single stray write can create a dynamic-mapped
    # `assets_{t}`/`entities_{t}`/`vectors_{t}` that only a rebuild can undo. The payload
    # carries the setting itself, so an edit to it re-invokes this resource on its own —
    # `provisioner_revision` is not bumped for it.
    cluster_settings = props.get("cluster_settings") or {}
    if cluster_settings:
        result = retry_with_backoff(
            lambda s=cluster_settings: apply_cluster_settings(client, s),
            description=f"cluster settings {sorted(cluster_settings)}",
            deadline=deadline,
        )
        summary["cluster_settings"][result] += 1

    # ISM policies
    for policy in props.get("ism_policies", []):
        result = retry_with_backoff(
            lambda p=policy: create_or_update_ism_policy(client, p["id"], p["body"]),
            description=f"ISM policy {policy['id']}",
            deadline=deadline,
        )
        summary["ism_policies"][result] += 1

    # Index templates
    for template in props.get("templates", []):
        result = retry_with_backoff(
            lambda t=template: create_or_update_index_template(client, t["name"], template_body(t)),
            description=f"index template {template['name']}",
            deadline=deadline,
        )
        summary["templates"][result] += 1

    # Rollover indexes with aliases
    for rollover in props.get("rollover_indices", []):
        result = retry_with_backoff(
            lambda r=rollover: create_rollover_index(
                client, r["name"], r["alias_write"], r["alias_read"], r.get("mappings")
            ),
            description=f"rollover index {rollover['name']}",
            deadline=deadline,
        )
        summary["rollover_indices"][result] += 1

    # Regular indexes (existing behavior)
    #
    # Geometry is verified BEFORE the create/converge attempt, not after: once
    # `create_index_if_not_exists` has run, a freshly-created index necessarily
    # matches its own declaration, so a check afterwards can only ever report
    # "match" and would never see the drift it exists to catch.
    for index in props.get("indices", []):
        body = index_body(index)
        expected_meta = ((body or {}).get("mappings") or {}).get("_meta")
        if expected_meta:
            result = retry_with_backoff(
                lambda i=index, m=expected_meta: verify_index_meta(client, i["name"], m),
                description=f"geometry check {index['name']}",
                deadline=deadline,
            )
            summary["index_geometry"][result] += 1

        result = retry_with_backoff(
            lambda i=index, b=body: create_index_if_not_exists(client, i["name"], b),
            description=f"index {index['name']}",
            deadline=deadline,
        )
        summary["indices"][result] += 1

    # Stable aliases on revision-named indexes (Search projections).
    # Runs after creation so the target always exists.
    for index in props.get("indices", []):
        aliases = index.get("aliases")
        if not aliases:
            continue
        result = retry_with_backoff(
            lambda i=index: ensure_aliases(client, i["name"], i["aliases"]),
            description=f"aliases for {index['name']}",
            deadline=deadline,
        )
        summary["aliases"][result] += 1

    # FGAC roles + mappings (existing behavior)
    for category in props.get("categories", []):
        result = retry_with_backoff(
            lambda c=category: upsert_fgac_role(
                client,
                c["name"],
                c["index_patterns"],
                c["allowed_actions"],
                c.get("cluster_permissions"),
                c.get("read_only_index_patterns"),
                c.get("content_index_patterns"),
                c.get("content_index_actions"),
            ),
            description=f"FGAC role {category['name']}",
            deadline=deadline,
        )
        summary["fgac_roles"][result] += 1
        result = retry_with_backoff(
            lambda c=category: upsert_role_mapping(client, c["name"], c["lambda_role_arns"]),
            description=f"FGAC role mapping {category['name']}",
            deadline=deadline,
        )
        summary["fgac_role_mappings"][result] += 1

    logger.info(
        "Provisioning complete in %.1fs — %s",
        time.monotonic() - run_started,
        "; ".join(f"{kind}: {dict(counts) or 'none'}" for kind, counts in summary.items()),
    )
    # Loud, greppable signal for the one non-fatal outcome that needs a
    # human: a live index whose mapping has drifted and can't be converged.
    conflicts = summary["indices"].get("conflict", 0)
    if conflicts:
        logger.error(
            "%d index(es) reported mapping CONFLICT — search behavior may be "
            "degraded until the owning indexer is invoked with "
            '{"action": "reindex"}. See earlier per-index error logs.',
            conflicts,
        )

    return "opensearch-provisioner-v2"


def handler(event, context):
    """Lambda entry point — CDK Provider-framework native.

    The onEvent handler RETURNS on success and RAISES on failure; the
    Provider framework owns the CloudFormation response. The previous
    crhelper (``CfnResource``) wiring inside the framework was a
    double-response: crhelper swallowed handler exceptions and POSTed its
    own response to CloudFormation while the framework — seeing a clean
    return — reported SUCCESS. A failed provisioning run (found live: an
    invalid events index template) therefore left the stack green with NO
    aliases, NO ISM policy, and NO FGAC mappings, and every downstream
    search consumer 403'd. Failure must fail the deploy.

    Delete is a deliberate no-op — indices and roles are retained (the
    domain may already be gone by the time delete fires).
    """
    request_type = event.get("RequestType", "")
    physical_id = "opensearch-provisioner-v2"
    if request_type in ("Create", "Update"):
        physical_id = create_or_update(event, context)
    else:
        logger.info("Delete request — retaining indices and roles (no-op)")
    return {"PhysicalResourceId": physical_id}
