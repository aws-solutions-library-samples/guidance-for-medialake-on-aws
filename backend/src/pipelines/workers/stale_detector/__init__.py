"""Stale provisioning detector worker package.

Scans the pipelines table on a schedule and fails any pipeline stuck in
``PROVISIONING`` for longer than the configured threshold.

"""
