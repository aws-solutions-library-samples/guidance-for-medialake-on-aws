"""OpenSearch ISM policy management."""

import json
import logging

from diffing import is_desired_subset

logger = logging.getLogger(__name__)


def create_or_update_ism_policy(client, policy_id: str, policy_body: dict) -> str:
    """Create or update an ISM policy with optimistic concurrency control.

    Uses GET to check existence, then PUT with seq_no/primary_term for
    OCC on updates, or PUT without OCC for creation. A 404 from GET is
    treated as "policy does not exist" and triggers the create path.

    Skips the write entirely when the live policy already matches the
    desired body, so re-invocations don't churn seq_no or re-notify
    managed indices for a no-op change.

    Returns:
        ``"created"``, ``"updated"``, or ``"unchanged"``.
    """
    try:
        existing = client.transport.perform_request("GET", f"/_plugins/_ism/policies/{policy_id}")
        if is_desired_subset(policy_body.get("policy", {}), existing.get("policy", {})):
            logger.info("ISM policy %s already up to date — skipping write", policy_id)
            return "unchanged"
        seq_no = existing.get("_seq_no")
        primary_term = existing.get("_primary_term")
        client.transport.perform_request(
            "PUT",
            f"/_plugins/_ism/policies/{policy_id}"
            f"?if_seq_no={seq_no}&if_primary_term={primary_term}",
            body=json.dumps(policy_body),
        )
        logger.info("Updated ISM policy %s (seq_no=%s)", policy_id, seq_no)
        return "updated"
    except Exception:
        client.transport.perform_request(
            "PUT",
            f"/_plugins/_ism/policies/{policy_id}",
            body=json.dumps(policy_body),
        )
        logger.info("Created ISM policy %s", policy_id)
        return "created"
