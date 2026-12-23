---
type: Platform Concept
title: Infrastructure Architecture (Observed CDK Graph)
description: CDK stack hierarchy, Lambda factory profiles, SSM contracts, FGAC roles, naming, and deployment
  gates.
status: stable
generated: { by: "kiro", at: "2026-12-19T01:02:21.069Z" }
verified:
  - by: process:validate-okf
    at: 2026-09-02T00:00:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-06T21:36:00+00:00
  - by: process:okf-quality-audit
    at: 2026-09-07T20:01:32+00:00
  - by: openwiki/0.7.1
    at: 2026-12-19T01:02:21.069Z
sources:
  - id: infra-app-py
    title: infra/app.py
    resource: ../../infra/app.py
  - id: infra-stacks
    title: infra/stacks
    resource: ../../infra/stacks
  - id: infra-constructs
    title: infra/constructs
    resource: ../../infra/constructs
  - id: infra-constants-layers-py
    title: infra/constants/_layers.py
    resource: ../../infra/constants/_layers.py
  - id: openwiki-source-f8547a01ca4cafa0e975a7f4
    resource: repo://backend/src/connectors/api/provisioning_flow.py
  - id: openwiki-source-9dcdafac0ae912ed16ae5734
    resource: repo://backend/src/pipelines/infra/provisioner.py
  - id: openwiki-source-ee383815c5f492714ab08acb
    resource: repo://infra/app.py
  - id: openwiki-source-1d86d369acc79759ba6a2243
    resource: repo://infra/base-config.json
  - id: openwiki-source-158c1a64eae4354c6eb3d236
    resource: repo://infra/config/models/merged_models.py
  - id: openwiki-source-3efc144aea339c27b07efe63
    resource: repo://infra/constants/_infrastructure.py
  - id: openwiki-source-38d1254d503bee7cb85f33c0
    resource: repo://infra/constructs/compute/base_lambda.py
  - id: openwiki-source-7b0a8ef8a98406faebd808f9
    resource: repo://infra/constructs/compute/domain_layer_digest.py
  - id: openwiki-source-30216a310cc98cd342e0fc31
    resource: repo://infra/constructs/compute/lambda_factory.py
  - id: openwiki-source-55f334ac4865bbb7999170e0
    resource: repo://infra/constructs/compute/lambda_settings.py
  - id: openwiki-source-1afd421be34c3dc13e2cab09
    resource: repo://infra/constructs/compute/published_version.py
  - id: openwiki-source-7a02534d742711711562d3d7
    resource: repo://infra/constructs/compute/python_lambda.py
  - id: openwiki-source-eb8eb3486677c4688bf2a1bb
    resource: repo://infra/constructs/compute/sdk_retry.py
  - id: openwiki-source-b2d46a68885f35c9ddef5a75
    resource: repo://infra/constructs/core/rule_target_dlq.py
  - id: openwiki-source-a7ef756d23e0e3bed5f19c60
    resource: repo://infra/custom_resources/publish_function_version/handler.py
  - id: openwiki-source-1eed30fb22c029ec18b3c143
    resource: repo://infra/stacks/entity_service_stack.py
  - id: openwiki-source-71f871b0b7df1f5e0737bc44
    resource: repo://infra/stacks/layer_build_stack.py
  - id: openwiki-source-30144e06e8f3b9ab660cf19e
    resource: repo://layers/buildspecs/build-domain-layer.yml
  - id: openwiki-source-25488235331b6c04c1d5ae0f
    resource: repo://layers/shared-utilities/python/shared_utilities/sdk_retry.py
id: concept-infrastructure-architecture
owners:
- media-platform
relationships:
- type: relates_to
  target: concept-domain-layering
  evidence: extracted
provenance:
  extracted:
  - Python AST finds 44 distinct *Stack constructor call sites in infra/app.py, not 47.
  - app.py contains explicit add_dependency edges; the graph is a DAG, not one linear Core→DataPlane→Layers→Services
    chain.
  - DataPlaneStack depends on CoreStack, PreDeploymentValidationStack and LayerBuildStack; service stacks
    have varying dependencies on API, data plane, core, auth, layer/build and other service stacks.
  - SSM Parameter Store is used widely, and many stacks also define CfnOutput values. The stacks use no
    export_name/import_value.
  inferred: []
---

# Infrastructure Architecture (Observed CDK Graph)

`infra/app.py` is a single Python CDK application with **44 distinct stack constructor call sites**
(AST count). The deployment topology is an explicit dependency DAG.

## Backbone

- `PreDeploymentValidationStack` gates many other stacks.
- `CoreStack` depends on validation and is a dependency of the data plane and many services.
- `LayerBuildStack` is a dependency of the data plane and Python service stacks.
- `DataPlaneStack` depends on core, validation and layer build.
- `ApiStack` depends on validation, auth, authorization and layer build.
- UI, initial-user, model/runtime, hydration, build and service stacks add their own dependencies.

There is no instantiated stack literally named `LayersStack` in `app.py`; the code uses
`LayerBuildStack`.

## Service and build stacks

The app includes domain service stacks plus connector/node/pipeline-node build stacks,
notifications/WebSocket/auth/UI stacks, models/audio/ONNX stacks, pipeline hydration, platform
console and deprovisioning.

## Cross-stack values

SSM Parameter Store is used extensively. Stacks also emit many `CfnOutput` values. The review found
no `export_name` or `ImportValue` (CloudFormation import) use, but that narrow check does not prove every cross-stack
reference is SSM-backed; constructor props and direct CDK references also exist.

## Domain layers

`LambdaLayers.DOMAIN_LAYER_NAMES` drives Python domain-layer builds. `models` is deliberately
outside that list because it is TypeScript.

**A stack refuses a stale domain layer.** Handler code ships with its service stack, while the
`domain/` and `infra/` packages it imports ship in the domain layer `LayerBuildStack` builds.
`domain_layer_source_digest` (`infra/constructs/compute/domain_layer_digest.py`) hashes exactly
what `build-domain-layer.yml` packages for one domain: `backend/src/{domain}/{domain,infra,stubs}`,
the layer's `pyproject.toml`, and `layers/uv.lock`.

- `LayerBuildStack` passes that digest to each domain-layer build as `SOURCE_DIGEST`. The build
  writes it to `…/layers/domain-{d}/python3.13/arm64/source-digest` after it has published the
  layer and stored its ARN.
- `PythonLambdaConstruct.lookup_domain_layer` adds one CloudFormation Rule per layer per stack. The
  Rule compares that SSM value with the digest of the stack's own synth. A mismatch fails the
  changeset with "Parameter validation failed: assertion error", before any resource changes.
- Deploy `LayerBuildStack` first, or in the same `cdk deploy`. `-c allowStaleDomainLayers=true`
  skips the Rule.

## Pattern anatomy

### The Lambda factory (`infra/constructs/compute/lambda_factory.py`)

Every service Lambda goes through `LambdaFactory`, which applies factory defaults, injects
standard env (incl. `EVENT_BUS_NAME`), builds VPC config when needed, and resolves a
**`LambdaProfile`**. Six named profiles exist (`lambda_profiles.py`): `API`, `API_PARALLEL`,
`BACKGROUND`, `HEAVY`, `LONG_IO`, `LIGHT` — memory/timeout presets replacing per-function
guesswork (S8's async-job worker uses `LONG_IO`; a profile or explicit memory+timeout is
mandatory, else `ValueError`). **Concurrency comes from `infrastructure.lambda` in
`base-config.json`**, which `app.py` registers per environment as `LambdaSettings`
(`lambda_settings.py`) for every factory to find. `provisioned_concurrency` resolves per function
as `functions` > `categories` (`api` = the `api`/`api_parallel`/`api_max` profiles, `authorizer`) >
`default`; defaults are authorizer 30, `media-api` 3, `assets-api` 2, `search-api` 1,
`agents-gateway-interceptor` 1, everything else 0. `reserved_concurrency`
has a global `enabled` switch, then `functions` > value set in code > `categories` > `default`.

A provisioned function's `live` alias points at a version published by
`Custom::LambdaPublishedVersion` (`infra/constructs/compute/published_version.py`), one publisher
Lambda and Provider per stack. It replaced `fn.current_version`. That logical id includes a hash of
each layer imported by ARN, and the hash covers CDK's process-global `Runtime.ALL`, so any new
`custom_resources.Provider` in the app moved it, and CloudFormation then created a Version for an
unchanged function, which Lambda refuses ("A version for this Lambda function exists"). The custom
resource carries a digest of the function's properties plus their deploy-time intrinsics (such as
SSM layer ARNs), so it re-runs when the function may have changed, and `PublishVersion` returns the
existing version when it has not.

### Layer budget guards

`_layer_guard`/`_node_layer_guard` enforce Lambda's 5-layer ceiling at synth time: base construct
layers are counted and extra layers beyond `MAX - BASE` raise a `ValueError` — the same budget
arithmetic that limits node manifests to two attachable layers (see [Node middleware](node-middleware.md)). The compute family also
includes `container_lambda` (image nodes), `custom_resource_provider` (the CR pattern used by 7+
seeders), and `domain_layer_build`.

### Asset hashing

`PythonLambdaConstruct` uses `AssetHashType.SOURCE` so the code asset key tracks files: a
no-op rebuild leaves the function's `Code` unchanged, so it neither updates the function nor
changes the published-version digest above.

### SSM as the cross-stack contract

Parameters follow `/{resource_prefix}/{environment}/<area>/<name>` (e.g. the layer contract
`/{prefix}/{env}/layers/{layer}/python{ver}/{arch}/arn` from `LambdaLayers.SSMPaths`; authorizer
ARN/id; API endpoint; escalator ARN imported by 28 consumers; satellite state-machine ARN). SSM
use is pervasive (229 infra files) and is how service stacks consume ApiStack/data-plane outputs
without CloudFormation exports.

### OpenSearch FGAC pattern

The provisioner (`opensearch/provisioner/roles.py`) upserts **idempotent FGAC roles named by
category** with index-pattern + allowed-action scoping, and maps backend IAM roles into them
(skip-if-configured writes). Workers get **category-scoped execution roles** (S4's schema indexer
runs under the schema FGAC role; the playback categories are pinned by
`infra/tests/stacks/test_playback_fgac_categories.py`) — index access is least-privilege by
category, not one shared writer role.

### Naming & validation gates

Resources follow `{resource_prefix}-{environment}-{name}` (shared `resource_naming.py`, 674L,
with satellite-specific naming tested separately). `PreDeploymentValidationStack` gates nearly
every stack in the dependency DAG (see the backbone section above), and
`check-deploy-completeness`/`post-deploy-check` close the gaps `cdk deploy --all` leaves
(documented in `runbook-operations`).

## Edge resources in us-east-1, and domain tagging

<!-- openwiki: broken internal link [../runbooks/runbook-operations.md] file "../runbooks/runbook-operations.md" does not exist. Fix the href or restore the target, then delete this comment. -->
Deployment procedure: [Operations runbook](../runbooks/runbook-operations.md).

- **EdgeStack.** Every environment gets `{prefix}-{env}-EdgeStack` in **us-east-1**, whatever its
  own region (`infra/app.py`, `infra/stacks/edge_stack.py`): the CLOUDFRONT-scope WAF WebACL, its
  `aws-waf-logs-{prefix}-{env}-cloudfront` logging, and optionally a DNS-validated ACM
  certificate for a custom domain. It publishes the ACL ARN to SSM in us-east-1, and the UIStack
  reads it through `CrossRegionSsmValue` (`infra/constructs/edge/cross_region_ssm.py`: a plain SSM
  lookup in the same region, an `AwsCustomResource` across regions). `ui_stack.add_dependency
  (edge_stack)` orders deploy and destroy. Consequence for operators: **every account must be
  CDK-bootstrapped in us-east-1** as well as in its own region.
- **Environment selection.** `-c environment=dev[,prod]` limits synthesis; an environment whose
  `account_id` differs from the caller's account is skipped with a warning
  (`resolve_environment_account` in `infra/app.py`).
- **Layer ordering.** Consumer stacks read layer ARNs from SSM as CloudFormation parameters, so a
  missing layer fails at deploy, not synth; 29 stacks declare an explicit dependency on
  `LayerBuildStack`.
- **Domain tags.** `DomainTagAspect` (`infra/constructs/core/domain_tags.py`) tags every Lambda
  function and alarm `medialake:domain`; platform observability attributes metrics and alarms by
  that tag (see `domain-platform_ops`).
- **SDK retries.** `SdkRetryDefaults` (`infra/constructs/compute/sdk_retry.py`, on the app root)
  sets `AWS_RETRY_MODE=standard` and `AWS_MAX_ATTEMPTS` on every Lambda function, so every AWS
  client a function creates (boto3, JS v3, Java v2, Rust) retries throttling with exponential
  backoff and jitter. `Lambda.sdk_retry_env` sizes the attempts from the timeout: 4 for a function
  of at most 60 s (in-request), 8 otherwise. A `botocore.config.Config(retries=...)` on a client
  still takes precedence. Compute the provisioners create at run time (per-pipeline node and
  trigger Lambdas, per-connector ingest Lambdas, satellite copies, Fargate task and Batch job
  definitions) gets the same variables from `shared_utilities.sdk_retry`; a test keeps the two
  policies identical.

## Regions and Bedrock model IDs

- **Region facts.** `Regions.DEPLOYABLE` (`infra/constants/_regions.py`) is the list of 17
  commercial Regions the deploy config accepts; GovCloud and China are unsupported.
  `Regions.FEATURES` maps a feature to the Regions that offer it, and `infra/app.py` prints
  `⚠ {feature} is not available in {region}; it deploys inert` for each feature
  `Regions.unavailable_features(region)` returns. Two keys cover Bedrock models:
  `bedrock.marengo_embed_3` (us-east-1, eu-west-1, ap-northeast-2) and `entities.semantic_search`
  (Titan Text Embeddings v2: every deployable Region except us-west-1 and ap-southeast-1). The only `us-east-1` resources in a stack outside
  us-east-1 are the edge resources described above.
- **`BedrockModels`** (`infra/constants/_bedrock.py`) is the table CDK uses for the few Bedrock IDs
  it fixes at synth: the interface agent's `BEDROCK_MODEL_ID`, the seeded Agent Fabric model
  profiles, and IAM ARNs. Per model it records each profile prefix, the deployable source Regions
  that prefix serves, and their destination Regions, plus the Regions with an in-Region ID.
  `inference_id(model_id, region, geography)` returns a prefixed ID or an ARN unchanged (a pin), and
  a bare ID the table does not know unchanged. Otherwise it returns the in-Region ID, else the most
  local profile (`geo_preference`: us; ca then us; eu; jp then apac; au then apac; in then apac;
  other ap- apac). When the model has no profile there it raises, so synth fails closed; it never
  chooses `global.` on its own. The Models service does not read this table: it discovers profiles
  at runtime (see `domain-models`).
- **Deploy-config keys.** Each environment in `deploy-config.yaml` may set `default_claude_model`
  (`sonnet-5.5`, the default; `sonnet-5`; `opus-5.5`; `haiku`, the latest Haiku) and
  `bedrock_geography` (`us`, `ca`, `eu`, `apac`, `jp`, `au`, `in` or `global`; unset = derived from
  `aws_region`). Both are validated by `EnvironmentConfig` (`infra/config/models/yaml_models.py`) and
  copied into `agents.default_claude_model` and `agents.bedrock_geography`
  (`infra/config/config_manager.py`). The interface agent uses `agents.interface_agent_model_id`
  when set, else the bare ID of `default_claude_model` (`infra/stacks/agents_service_stack.py`).
- **IAM.** The agent runtimes' Bedrock grants use the stack partition and Region `*`. Search's
  Marengo grant names the foundation model in every destination Region of the geographic profile
  for the stack Region (`infra/stacks/search_service_stack.py`), because Bedrock may route the call
  to any of them.
- **`MEDIALAKE_DEPLOY_CONFIG`** (`DeployConfig.PATH_ENV`, `infra/constants/_deploy.py`) points the
  app at another deploy config by absolute path; `ConfigLoader.load_deploy_config` rejects a
  relative or missing path. `infra/tests/test_regional_synth.py` uses it to synthesize the app in
  eu-west-1 and us-west-2 and fails on any Region literal outside the edge exception
  (`infra/tests/_regional_leaks.py`).

## Entity tables

`EntityServiceStack` owns two DynamoDB tables for entities, both through the shared
`DynamoDBTable` construct and both with KEYS_ONLY global secondary indexes:

- `entities-data` holds one partition per entity (and one per linked asset). Its indexes are
  the maintenance enumeration, Trash and relay indexes from `NeptuneGraph.ENTITIES_DATA_INDEXES`.
  Its stream (`NEW_IMAGE`) feeds the Activity relay.
- `entities-control` holds tenant- and system-lifetime records (catalogs, pointers, leases,
  idempotency rows, purge jobs). It has a TTL attribute and no stream.

Removal policy, deletion protection and the point-in-time recovery window come from the optional
`entities.storage` deploy settings. Every function that touches entity data receives both table
names (`ENTITIES_DATA_TABLE_NAME`, `ENTITIES_CONTROL_TABLE_NAME`) and is granted through one helper
(`infra/stacks/entity_service_stack.py`, `infra/constructs/data/tables.py`).

## Entity dead-letter queues, verifier and alarms

- Every classic EventBridge rule target in `EntityServiceStack` has a dead-letter queue: the
  schedules, and the app-bus consumers where the Region has no EventsV2. Where it has, the
  app-bus consumers are EventsV2 subscribers that keep the same retry policy and report delivery
  failures to the stack's shared delivery-failure queue (`_app_bus_target_options`,
  `infra/constructs/data/app_bus.py`). The per-target queues come
  from `RuleTargetDlqs` (`infra/constructs/core/rule_target_dlq.py`), which owns one
  customer-managed KMS key with rotation. EventBridge cannot deliver to a queue under the
  AWS-managed SQS key, so the key policy admits `events.amazonaws.com` (same account) and
  same-account callers through SQS. Targets retry 4 times for at most 2 hours. Targets that share
  a key name share a queue (`_rule_target_options` in `infra/stacks/entity_service_stack.py`).
- `ProjectionVerifierFn` runs in the VPC on the entities read role, which is also the API role,
  so IAM does not make it read-only; its code makes no writes. The erasure worker gets its name
  in `ENTITY_PROJECTION_VERIFY_FUNCTION_NAME` and an invoke grant.
- The identity erasure worker and the Activity purge-docs function are invoked asynchronously
  (classic rule or EventsV2 subscriber). Each has an on-failure destination on its own KMS queue
  (`configure_async_invoke`, 2 retries), so a failed invocation keeps its event on either bus.
- The view revalidation worker and sweep read the entity tables only; their writes go to the
  entity-views table.
- `EntityCountDriftFn` runs daily. It compares sampled link counts in the indexes with the `REL#`
  rows and publishes `CountDrift` (`MediaLake/EntityCountDrift`). Two alarms watch it: any drift
  above zero, and the function failing. Its role has no table write grant.
- Alarms also cover the Activity relay, batch writes and purge jobs. Thresholds come from the
  optional `entities.alarms` deploy setting.
- The indexer, read-plane projector, Activity relay and drift check are granted the entity tables
  without delete. The API role keeps `DeleteItem` for its own row families.

## Related

* relates to [Backend Layout and Layering (Observed State)](domain-layering.md)

## How to apply — service stack compute (verified shape)

Verified against `audit_service_stack.py` / `asset_service_stack.py`:

```python
factory = LambdaFactory(self, "LambdaFactory", props=LambdaFactoryProps(
    environment=environment, resource_prefix=resource_prefix,
    event_bus_name=props.event_bus_name, ...))

worker_fn = factory.worker_function(          # or factory.api_function for the API Lambda
    "AuditWorkerFn",
    entry="backend/src/audit/workers/index_audit_events",
    domain_layer=audit_domain_layer,          # required domain-layer wiring
    layers_extra=[opensearch_layer],          # max 2 — synth-time guard
    vpc=True,
    environment_variables={**common_env, ...},
)
```

Sizing comes from a `LambdaProfile` (or explicit memory+timeout — mandatory). Queues via
`ManagedQueue`, cross-stack values via SSM (`/{prefix}/{env}/...`), names via the shared
`resource_naming` helpers so the deprovision sweeper can see them.
