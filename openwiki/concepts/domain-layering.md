---
type: Platform Concept
title: Backend Layout and Layering (Observed State)
description: Observed Python service layering across API, domain, infrastructure adapters, workers, and
  domain Lambda layers.
status: stable
generated: { by: "kiro", at: "2026-10-09T00:44:48.883Z" }
verified:
- by: process:validate-okf
  at: '2026-09-02T00:00:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-06T21:36:00+00:00'
- by: process:okf-quality-audit
  at: '2026-09-07T20:01:32+00:00'
sources:
- id: backend-src
  title: backend/src
  resource: ../../backend/src
- id: infra-constants-layers-py
  title: infra/constants/_layers.py
  resource: ../../infra/constants/_layers.py
id: concept-domain-layering
owners:
- media-platform
- platform-architecture
relationships:
- type: relates_to
  target: concept-event-driven-architecture
  evidence: extracted
provenance:
  extracted:
  - infra/constants/_layers.py defines 24 Python domain layers plus models as a non-Python observable
    domain.
  - Most Python services have api/handler.py, api/routes/, domain/, infra/, and workers/, but the shape
    is not universal.
  - 'Ten Python domain/ files import AWS-coupled packages: eight import Powertools Logger only; config/domain/capability_registry.py
    imports boto3+DynamoDB Key; connectors/domain/cross_account_presigned.py imports boto3+botocore; users/domain/services.py
    imports botocore ClientError.'
  - models uses TypeScript api/application/domain/infra/workers rather than the Python layout.
  inferred: []
---

# Backend Layout and Layering (Observed State)

The common Python service shape is:

- `api/handler.py` plus `api/routes/`
- `domain/`
- `infra/`
- optional `workers/`

This is a **common pattern, not a universal fact**. `models` is TypeScript and uses
`api/application/domain/infra/workers`. Platform services such as WebSocket transport and
deprovision use different layouts. Worker triggers include EventBridge, queues, streams and
schedules; a `workers/` directory alone does not identify the trigger.

## Current boundary exceptions

The intended boundary is that AWS adapters live outside `domain/`, but the current code is not
fully pure:

- Direct SDK coupling: `config/domain/capability_registry.py` imports `boto3` and DynamoDB `Key`;
  `connectors/domain/cross_account_presigned.py` imports `boto3` and `botocore.config.Config`.
- Runtime coupling: `users/domain/services.py` imports `botocore.exceptions.ClientError`.
- Logging coupling: domain service/rule modules in agents, collections, dashboard, permissions,
  prompts, teams and users import Powertools `Logger`.

These are implementation facts, not automatically defects; they are recorded so a future boundary
cleanup starts from the real state.

## Domain enumeration

`LambdaLayers.DOMAIN_LAYER_NAMES` is the build list for Python domain layers.
`OBSERVABLE_DOMAIN_NAMES` adds the TypeScript `models` domain for observability. Neither list is a
complete inventory of deployed platform services (auth, uploads, notifications, WebSocket
transport and deprovision are documented separately in the domains index).

## Related

* relates to [Service Communication Architecture (Observed State)](event-driven-architecture.md)
