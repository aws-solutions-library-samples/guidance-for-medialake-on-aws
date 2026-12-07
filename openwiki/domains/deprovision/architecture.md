---
type: Domain Reference
title: Deprovision architecture
description: The components of the Deprovision service, how the sweeper is triggered, the stores it reads, and code-derived structural facts.
status: draft
owners:
- media-platform
resource_refs:
- construct:DeprovisionService
sources:
- id: deprovision-construct
  title: infra/constructs/domain/deprovision.py
  resource: ../../../infra/constructs/domain/deprovision.py
- id: deprovision-stack
  title: infra/stacks/deprovision_stack.py
  resource: ../../../infra/stacks/deprovision_stack.py
- id: sweeper-handler
  title: backend/src/deprovision/sweeper/handler.py
  resource: ../../../backend/src/deprovision/sweeper/handler.py
- id: resource-sweeper
  title: layers/shared-utilities/python/shared_utilities/resource_sweeper.py
  resource: ../../../layers/shared-utilities/python/shared_utilities/resource_sweeper.py
- id: app
  title: infra/app.py
  resource: ../../../infra/app.py
provenance:
  extracted:
  - 'placeholder'
  inferred:
  - The components, triggers and stores of the Deprovision service.
---

# Deprovision architecture

## Components

```mermaid
flowchart LR
    cfn[CloudFormation] -- Delete --> cr[DeprovisionResource]
    cr --> provider[Provider function]
    provider -- RequestResponse invoke --> sweeper[Sweeper function]
    operator[Operator] -- invoke --> sweeper
    sweeper --> tables[(11 service tables)]
    sweeper --> kms[Core KMS key]
    sweeper --> aws[Runtime AWS resources]
    stack[DeprovisionStack] --> ssm[SSM sweeper ARN parameter]
```

The diagram shows the custom resource and the operator as the two triggers of the sweeper, and
the tables, key and AWS resources the sweeper uses.

`DeprovisionStack` (`infra/stacks/deprovision_stack.py`) holds one `DeprovisionService` construct.
The construct creates:

- the sweeper function `{prefix}-{env}-deprovision-sweeper`, with its log group and role;
- the provider function `{prefix}-{env}-deprovision-provider`, with inline code and its log group;
- the CloudFormation custom resource provider and the `DeprovisionResource` custom resource.

The stack adds the SSM parameter that holds the sweeper's ARN and the output `SweeperLambdaArn`.
The stack references no other stack's resources. It reads the service tables by name.

## Deployment ordering

`infra/app.py` creates the Deprovision stack last and adds a stack dependency on every other
stack in the environment. CloudFormation deploys it after them and deletes it before them, so the
sweeper runs while every service table and runtime resource exists. A stack that the application
does not instantiate, such as the optional webhooks stack when it is disabled, is not in the
dependency list.

## Triggers

| Trigger | Path | Result |
|---|---|---|
| Stack delete | CloudFormation sends a Delete request to the provider, which invokes the sweeper synchronously with `{"action": "sweep", "trigger": "cfn_delete"}`. | A full sweep. The provider fails the request unless the sweep returns `success`. |
| Stack create or update | The provider receives the request and returns the physical identifier. | No sweep. |
| Operator invocation | A direct invoke of the function named in the SSM parameter. | A sweep or a verify, by the `action` key. |

## Stores

The service owns no store. It reads the registry rows in the tables listed in the
[overview](overview.md#configuration) and updates them: it deletes a row after a confirmed
deletion and stamps a row whose resource was absent. Two of the swept tables, `reviews` and
`models-runtime`, are encrypted with the core customer-managed key, which the sweeper's role can
use only through DynamoDB. `infra/tests/stacks/test_deprovision_table_coverage.py` synthesizes the
application and checks that every swept name is a deployed table and that the customer-managed
tables are covered by the key grant.

## Related

- [Overview](overview.md)
- [Resource types](resource-types.md)

---

Every section from here to the end of the page is derived from the code by
`tools/knowledge/refresh_structural_facts.py` and is not edited by hand.

## Structural facts

<!-- generated:facts:begin -->
<!-- generated:facts:end -->
