"""Best-effort desired-state comparison for provisioner skip logic.

Each provisioning step now reads the live object and skips its write when
the desired state is already present, so a re-invoked custom resource does
not touch configuration that is already correct (no security-config churn,
no audit noise, and clear "unchanged" log lines).

The comparison is deliberately conservative in the safe direction:

* ``is_desired_subset`` only checks the keys/values the provisioner
  *declares*. Server-added bookkeeping fields (``last_updated_time``,
  ``schema_version``, ``reserved`` flags, ...) are ignored.
* A false NEGATIVE (state looks different when it isn't) merely causes an
  extra idempotent PUT — the pre-skip behavior. A skip only happens when
  every declared value is verifiably present.
"""


def _scalars_equal(desired: object, existing: object) -> bool:
    """Compare scalars, tolerating OpenSearch's string normalization.

    The settings API returns numbers and booleans as strings (e.g.
    ``"number_of_shards": "1"``, ``"is_write_index": "true"``), so compare
    case-insensitive string forms when direct equality fails.
    """
    if desired == existing:
        return True
    return str(desired).lower() == str(existing).lower()


def is_desired_subset(desired: object, existing: object) -> bool:
    """Return True when ``desired`` is fully present within ``existing``.

    * dicts: every desired key must exist in ``existing`` with a
      subset-equal value (extra existing keys are ignored).
    * lists of scalars: order-insensitive equality (e.g. ``backend_roles``
      order is not significant) — but element SETS must match exactly, so
      stale extras in the live object still trigger a convergence write.
    * lists of objects: same length, element-wise subset comparison
      (order matters, e.g. ``index_permissions``).
    * scalars: equality with string-normalization fallback.
    """
    if isinstance(desired, dict):
        if not isinstance(existing, dict):
            return False
        return all(
            key in existing and is_desired_subset(value, existing[key])
            for key, value in desired.items()
        )
    if isinstance(desired, list):
        if not isinstance(existing, list) or len(desired) != len(existing):
            return False
        if all(not isinstance(item, (dict, list)) for item in [*desired, *existing]):
            return sorted(str(i).lower() for i in desired) == sorted(
                str(i).lower() for i in existing
            )
        return all(is_desired_subset(d, e) for d, e in zip(desired, existing, strict=True))
    return _scalars_equal(desired, existing)
