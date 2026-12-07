---
type: Platform Concept
title: Satellite Region Control Plane (Observed)
description: Satellite-region provisioning and health across Config, Connectors, Pipelines, and cross-account
  resources.
status: stable
generated: { by: "kiro", at: "2026-10-09T00:44:48.883Z" }
verified:
- by: process:validate-okf
  at: '2026-09-03T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src-config-api-routes-register-satellite-py
  title: backend/src/config/api/routes/register_satellite.py
  resource: ../../backend/src/config/api/routes/register_satellite.py
- id: backend-src-config-api-routes-decommission-satellite-py
  title: backend/src/config/api/routes/decommission_satellite.py
  resource: ../../backend/src/config/api/routes/decommission_satellite.py
- id: backend-src-config-workers-satellite-manager
  title: backend/src/config/workers/satellite_manager
  resource: ../../backend/src/config/workers/satellite_manager
- id: backend-src-config-workers-satellite-health-check
  title: backend/src/config/workers/satellite_health_check
  resource: ../../backend/src/config/workers/satellite_health_check
- id: backend-src-config-workers-satellite-artifact-sync
  title: backend/src/config/workers/satellite_artifact_sync
  resource: ../../backend/src/config/workers/satellite_artifact_sync
- id: backend-src-config-workers-satellite-layer-sync
  title: backend/src/config/workers/satellite_layer_sync
  resource: ../../backend/src/config/workers/satellite_layer_sync
- id: backend-src-connectors-api-provisioner-py
  title: backend/src/connectors/api/provisioner.py
  resource: ../../backend/src/connectors/api/provisioner.py
- id: backend-src-pipelines-infra-satellite-pipeline-provisioner-p
  title: backend/src/pipelines/infra/satellite_pipeline_provisioner.py
  resource: ../../backend/src/pipelines/infra/satellite_pipeline_provisioner.py
- id: backend-src-pipelines-domain-satellite-validation-py
  title: backend/src/pipelines/domain/satellite_validation.py
  resource: ../../backend/src/pipelines/domain/satellite_validation.py
- id: infra-constructs-domain-satellite-support-py
  title: infra/constructs/domain/satellite_support.py
  resource: ../../infra/constructs/domain/satellite_support.py
id: concept-satellite-regions
owners:
- media-platform
relationships:
- type: relates_to
  target: domain-config
  evidence: extracted
- type: relates_to
  target: domain-connectors
  evidence: extracted
- type: relates_to
  target: domain-pipelines
  evidence: extracted
provenance:
  extracted:
  - Config exposes satellite register/update/list/get/health/sync/decommission routes and manager/health/artifact/layer/redrive
    workers.
  - The connector provisioner runs in a satellite account through its provisioning role (`ConnectorProvisioner.for_satellite`) and deploys the same Worker; the pipelines package contains a satellite provisioner and validation code.
  - infra/constructs/domain/satellite_support.py and satellite tests exist.
  inferred: []
---

# Satellite Region Control Plane (Observed)

The code implements a satellite-region control plane spanning Config, Connectors and Pipelines:

- Config owns registration, region status, synchronization and decommission routes plus
  provisioning/health/artifact/layer/redrive workers.
- Connectors provision satellite connector resources and ingest satellite object events.
- Pipelines validate and provision satellite pipeline resources.
- CDK contains shared satellite support constructs and resource-naming tests.

## Scope limit

This evidence proves specific satellite provisioning paths. It does **not** prove the entire data
plane, every service or every consistency path is active-active multi-region. Legacy
“multi-region/multi-account architecture” claims must be checked resource-by-resource against these
provisioners, IAM roles, event relays and teardown paths.

## Related

* relates to [Config Domain](../domains/config/overview.md)
* relates to [Connectors Domain](../domains/connectors/overview.md)
* relates to [Pipelines Domain](../domains/pipelines/overview.md)
