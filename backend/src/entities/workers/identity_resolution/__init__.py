"""Identity Resolution Worker — 3-pass duplicate entity detection.

Triggered by ``EntityCreated`` events via SQS. For each newly created entity,
runs a 3-pass resolution algorithm:

1. **Pass 1 — OpenSearch keyword match**: multi_match on ``name``, ``aliases``,
   and ``external_ids`` (up to 20 candidates).
2. **Pass 2 — Neptune graph structural match**: shared external IDs,
   shared edges, and graph proximity scoring against candidates.
3. **Pass 3 — Score threshold evaluation**: implemented in ``resolver.py``.
   Routes to auto-merge (combined score >= 0.85), review queue
   (>= 0.60), or no-op based on the top structural score.

"""
