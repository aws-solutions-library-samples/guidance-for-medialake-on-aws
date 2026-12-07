"""Service-layer modules for the Platform Console API.

Kept import-light on purpose: importing this package must NOT pull in the
AWS-dependent console adapters, so the pure ``command_guard`` module can be
unit-tested without boto3 / opensearch-py / httpx installed.
"""
