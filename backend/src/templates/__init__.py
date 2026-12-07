"""Templates Service — catalog, packaging, distribution, and import-orchestration.

Backend domain service for reusable single-domain configuration patterns
(pipelines, prompts, schemas, nodes, agents). Implements the two-plane model:
an external distribution plane (Media Lake-authored packages + standalone
resources seeded from ``extensions/templates/`` at deploy time) and an internal
authoring plane (tenant/platform templates), plus the import (instantiate)
engine.

"""
