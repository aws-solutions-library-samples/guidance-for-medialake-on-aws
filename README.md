# Guidance for a Media Lake on AWS 2.0 (Beta)

A domain-oriented, event-driven digital asset management (DAM) platform with a themed
glassmorphism UI. Media Lake lets teams ingest, search, organize, and process media assets
(images, video, audio) at scale on AWS serverless infrastructure.

> [!IMPORTANT]
> **Media Lake 2.0 is a complete rewrite of Media Lake 1.x, and it is in beta.**
>
> - **No upgrades.** An existing Media Lake 1.x deployment cannot be upgraded to 2.0, and there
>   are currently no migration or transition scripts. Deploy 2.0 as a new, separate deployment.
> - **Breaking changes between beta versions.** Until the 2.0.0 release, each beta can change
>   APIs, configuration and stored data in ways that are not compatible with the previous beta.
>   Moving to a new beta means deploying it as a new deployment; there is no in-place upgrade.
>   See [CHANGELOG.md](CHANGELOG.md) for what changed in each beta.

> **Table of Contents**
>
> - [Features](#features)
> - [Releases](#releases)
> - [Architecture](#architecture)
> - [Cost](#cost)
> - [Prerequisites](#prerequisites)
> - [Quick Start](#quick-start)
> - [Configuration](#configuration)
> - [Deployment](#deployment)
> - [Deployment Validation](#deployment-validation)
> - [Running the Guidance](#running-the-guidance)
> - [Next Steps](#next-steps)
> - [Cleanup](#cleanup)
> - [Local Frontend Development](#local-frontend-development)
> - [Development](#development)
> - [Documentation](#documentation)
> - [FAQ, Known Issues, and Additional Considerations](#faq-known-issues-and-additional-considerations)
> - [Contributing and security](#contributing-and-security)
> - [License](#license)
> - [Notices](#notices)
> - [Authors](#authors)

## Features

- Browse, search, and manage media assets (images, video, audio)
- Organize assets into collections (personal and shared)
- Visual workflow canvas for AI/automation pipelines
- AI assistant (interface agent) backed by Bedrock AgentCore
- Customizable dashboard with drag-and-drop widgets
- Multi-tenant with tenant isolation, fine-grained permissions (Cedar / Amazon Verified Permissions)
- Multi-language support (English, French)
- 14 built-in themes with light/dark modes and aurora glassmorphism effects

## Releases

Media Lake 2.0 is in beta and is published on the
[`v2-beta`](https://github.com/aws-solutions-library-samples/guidance-for-medialake-on-aws/tree/v2-beta)
branch. Each beta is a tagged pre-release (`v2.0.0-beta.N`) with release notes on the
[Releases](https://github.com/aws-solutions-library-samples/guidance-for-medialake-on-aws/releases)
page; [`CHANGELOG.md`](CHANGELOG.md) lists the changes in each version. Media Lake 1.x stays on
the `main` branch.

## Architecture

Media Lake 2.0 is four codebases that deploy together as a single CDK app:

| Codebase     | Path        | Stack                                                                 |
| ------------ | ----------- | --------------------------------------------------------------------- |
| Frontend     | `frontend/` | React 19, TypeScript, Vite 7, Tailwind CSS 4, React Aria Components    |
| Backend      | `backend/`  | Domain Python Lambda service packages (domain-driven)                 |
| Infrastructure | `infra/`  | AWS CDK (Python), one set of stacks per environment                   |
| Layers       | `layers/`   | Shared Lambda layers + per-domain layers (built by CodeBuild)         |

### System overview

Who calls whom. Ports are in the network overview below and in the linked pages.

```mermaid
flowchart TB
    users(["Browser, API and MCP clients"])
    senders(["External webhook senders"])

    subgraph edge["Edge"]
        cf["CloudFront + WAF"]
        cognito["Cognito + WAF"]
        ws["WebSocket API"]
        hooks["Hooks API + WAF"]
    end

    rest["REST API + WAF<br/>Lambda authorizer,<br/>Verified Permissions"]

    subgraph compute["Compute"]
        svc["Domain service Lambdas<br/>APIs and workers"]
        pipe["Pipeline runs<br/>Step Functions, node Lambdas,<br/>Fargate tasks, Batch GPU"]
        agents["Agents<br/>Bedrock AgentCore"]
        models["Runtime models<br/>SageMaker, Lambda"]
    end

    subgraph data["Data and events"]
        ddb[("DynamoDB")]
        s3[("S3")]
        os[("OpenSearch")]
        nep[("Neptune")]
        bus["EventBridge"]
    end

    users --> cf
    users -->|"sign-in"| cognito
    users -->|"realtime"| ws
    users -->|"chat stream"| agents
    senders --> hooks
    cf -->|"UI and media"| s3
    cf -->|"/v1/*"| rest
    cf -->|"/mcp"| agents
    rest --> svc
    hooks --> svc
    agents -->|"tools"| rest
    svc --> ddb
    svc --> s3
    svc --> os
    svc --> nep
    svc -->|"publish, consume"| bus
    svc -->|"start"| pipe
    svc -->|"invoke"| models
    svc -->|"push"| ws
    pipe --> s3
```

Each arrow with its port, route and the control that allows it:
[Traffic flows](openwiki/concepts/network/traffic-flows.md) and the
[connectivity matrix](openwiki/concepts/network/connectivity-matrix.md).

### Network overview

Where things run. Most compute runs outside the VPC. The VPC holds the two data stores
that have no public endpoint, the Lambdas that use them, pipeline containers and
runtime models.

```mermaid
flowchart TB
    internet(["Internet"])

    subgraph outside["Outside the VPC, on AWS-managed networks"]
        edgesvc["CloudFront, API Gateway, Cognito"]
        olam["Most Lambdas, Step Functions,<br/>AgentCore, CodeBuild"]
    end

    subgraph vpc["VPC, three availability zones"]
        subgraph private["Private subnets"]
            vlam["Lambdas that use<br/>OpenSearch or Neptune"]
            nodes["Pipeline Fargate tasks<br/>and Batch GPU instances"]
            os[("OpenSearch")]
            nep[("Neptune")]
            vpce["VPC endpoints<br/>S3, DynamoDB, Secrets Manager,<br/>EventBridge"]
        end
        subgraph public["Public subnets"]
            nat["NAT gateways"]
        end
        subgraph model["Isolated model subnets"]
            models["Runtime models"]
            ms3["S3 endpoint<br/>three buckets only"]
        end
    end

    internet -->|"TCP 443"| edgesvc
    edgesvc -->|"invoke"| olam
    edgesvc -->|"invoke"| vlam
    vlam -->|"TCP 443"| os
    vlam -->|"TCP 8182"| nep
    vlam -->|"TCP 443"| vpce
    nodes -->|"TCP 443"| vpce
    vlam -->|"other AWS APIs"| nat
    nodes -->|"AWS and third-party APIs"| nat
    nat -->|"outbound only"| internet
    models -->|"TCP 443"| ms3
```

- Nothing in the VPC accepts a connection from the internet.
- Inside the VPC only TCP 443 and TCP 8182 cross a security group.
- The model subnets have no route to the internet.
- Media Lake creates this VPC by default. It can also deploy into a VPC you already
  have ([existing VPC](#deploying-into-an-existing-vpc-networkexisting_vpc)).

### A request, end to end

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant CF as CloudFront + WAF
    participant API as REST API + WAF
    participant AZ as Lambda authorizer
    participant L as Service Lambda
    participant D as DynamoDB, OpenSearch,<br/>Neptune, S3
    participant E as EventBridge
    participant W as Worker Lambdas

    B->>CF: HTTPS request to /v1/*
    CF->>API: HTTPS, adds origin secret header
    API->>AZ: check token and permissions
    AZ-->>API: allow or deny
    API->>L: invoke
    L->>D: read and write
    L->>E: publish event
    L-->>B: response, back through API and CloudFront
    E->>W: deliver event
    W->>D: update indexes and projections
```

### Network documentation

The diagrams above are summaries. The pages under [`openwiki/concepts/network/`](openwiki/concepts/network/overview.md)
show each path with its source, destination, protocol and port.

| Page | What it shows |
| ---- | ------------- |
| [VPC and subnets](openwiki/concepts/network/vpc-and-subnets.md) | CIDRs, route tables, NAT gateways, VPC endpoints, and what runs in each subnet tier |
| [Security groups and ports](openwiki/concepts/network/security-groups-and-ports.md) | Every security group rule and every port in use |
| [Traffic flows](openwiki/concepts/network/traffic-flows.md) | One diagram per flow: edge, API to data stores, outbound, pipeline nodes, runtime models, satellite model locations |
| [Connectivity matrix](openwiki/concepts/network/connectivity-matrix.md) | One table of every path, and the paths that do not exist |
| [Existing VPC mode](openwiki/concepts/network/existing-vpc.md) | What changes in a VPC you already have, and the deploy-time checks |
| [Internet egress](openwiki/concepts/network/internet-egress.md) | What still needs internet access when every VPC endpoint is on |

### Design principles

- **Domain-driven**: each backend domain has a pure `domain/` layer (no AWS imports), an
  `infra/` layer (DynamoDB / OpenSearch / Neptune adapters), and `api/` + `workers/` handlers.
- **Event-driven**: domains announce changes as EventBridge events; a request that needs another
  domain's answer calls its API with a signed, on-behalf-of request. Domain stacks never depend
  on each other.
- **Tenant isolation**: all data is partitioned by `TENANT#{tenantId}`.
- **SSM-only cross-stack references**: no `Fn.importValue` / CloudFormation exports. Stacks
  publish and resolve values through SSM Parameter Store, so they can be updated independently.

### Stack hierarchy

Stacks are created per environment and named `{resource_prefix}-{environment}-{Stack}`
(e.g. `<prefix>-<env>-AuthStack`). All stacks depend on a pre-deployment validation stack that runs first.

```
PreDeploymentValidationStack            (log-group cleanup, runs first)
├── LayerBuildStack                     (CodeBuild → shared + domain Lambda layers → SSM)
├── CoreStack                           (VPC, KMS, security groups, VPC endpoints)
│     └── DataPlaneStack                (DynamoDB, Neptune, S3, EventBridge, OpenSearch + FGAC)
├── AuthStack                           (Cognito user/identity pools, triggers)
│     └── AuthorizationStack            (Amazon Verified Permissions / Cedar policy store)
│           └── ApiStack                (REST API Gateway, WAF, Lambda authorizer)
│                 └── domain ServiceStacks (assets, search, pipelines, nodes, models, …)
├── NotificationsStack                  (notification delivery, EventBridge bus)
├── WebsocketTransportStack             (WebSocket API for realtime updates)
├── EdgeStack (us-east-1)               (CloudFront WAF WebACL, optional certificate)
├── UIStack                             (CloudFront, S3, CodeBuild UI build)
├── InitialUserStack                    (provisions the first Cognito admin user)
└── DeprovisionStack                    (deployed last / destroyed first; sweeps runtime resources)
```

Build-support stacks (`ConnectorBuildStack`, `NodeBuildStack`, `PipelineNodeBuildStack`) package
connector and pipeline-node artifacts via CodeBuild.

The stack definitions in [`infra/stacks/`](infra/stacks/) are the reference for each stack's
resources, dependencies and cross-stack SSM contracts.

## Tech Stack

**Frontend** — React 19, TypeScript, Vite 7, Tailwind CSS 4, React Aria Components,
TanStack Router + Query, Zustand, Ky, i18next, Framer Motion.

**Backend** — Python 3.13 Lambda handlers (+ a few Node.js handlers for the Models domain),
Pydantic, AWS Lambda Powertools, domain-driven layering.

**Infrastructure** — AWS CDK (Python): Cognito, Amazon Verified Permissions, API Gateway
(REST + WebSocket), Lambda, DynamoDB, OpenSearch (FGAC), Neptune Serverless (openCypher), EventBridge,
Step Functions, S3 + CloudFront, CodeBuild, WAF, Bedrock AgentCore.

## Cost

You are responsible for the cost of the AWS services used while running this Guidance. Costs
depend on the Region, the volume of media you ingest, which pipelines you run on it, and the AI
models those pipelines call.

Cost tables for Media Lake 2.0, covering the base services of an idle deployment and a
usage-based example, will be added before general availability.

We recommend creating a [budget](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html)
through [AWS Cost Explorer](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/) to help
manage costs. Prices are subject to change; for full details, see the pricing page for each AWS
service used in this Guidance.

## Prerequisites

To deploy:

- **Node.js 24** (see `.nvmrc`), for the AWS CDK CLI
- **Python 3.13+** with `pip` and `venv`
- **AWS CLI v2**, configured with credentials (`aws configure` or a named profile)
- **AWS CDK CLI** (`npm install -g aws-cdk`)
- **make** (optional; used by `make deploy-configure` and `make deploy`)

Docker and `uv` are not needed. Lambda layers, pipeline nodes, connectors, container images and the
frontend are built by AWS CodeBuild during the deploy.

To develop (tests, linting, local frontend), you also need **uv** and **pnpm**; see [Development](#development).

## Quick Start

```bash
# 1. Clone the v2 branch (the default branch, main, is Media Lake 1.x)
git clone -b v2-beta https://github.com/aws-solutions-library-samples/guidance-for-medialake-on-aws.git
cd guidance-for-medialake-on-aws

# 2. Install the CDK app's Python dependencies in a virtual environment
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r infra/requirements.txt
#    (or `make venv`, which creates infra/.venv; make targets then use it automatically)

# 3. Create infra/deploy-config.yaml with the interactive wizard
#    (environments, region, initial admin user — see Configuration below)
make deploy-configure

# 4. Bootstrap CDK once per account, in your region and in us-east-1
cdk bootstrap aws://<ACCOUNT_ID>/<REGION>
cdk bootstrap aws://<ACCOUNT_ID>/us-east-1

# 5. Deploy
make deploy
```

> Using a named AWS profile? Add `PROFILE=<aws-profile>` to any make target,
> e.g. `make deploy-configure PROFILE=<aws-profile>` and `make deploy PROFILE=<aws-profile>`.
> The wizard checks whether both regions are bootstrapped and prints the exact commands if not.

## Configuration

Configuration lives in `infra/` and is resolved at synth time by the `ConfigManager`
(`infra/config/config_manager.py`). There are two things to know: the **environment list +
initial user** (`deploy-config.yaml`) and the **3-layer settings hierarchy**.

### Environments and the initial admin user — `infra/deploy-config.yaml`

This is the file you almost always create before a first deploy. The easiest way is the
interactive wizard:

```bash
make deploy-configure
```

The wizard walks you through each setting with explanations and examples, runs preflight
checks against your AWS credentials (including whether CDK is bootstrapped), validates the
result against the same schema the CDK uses, and backs up any existing file before writing.
You can also copy `infra/deploy-config.example.yaml` and edit it by hand.

The file defines which environments exist (the CDK app builds stacks for **every** environment
listed here), their AWS region, the **resource naming prefix**, and the
**initial Cognito admin user**:

```yaml
resource_prefix: ml2                    # global naming prefix (optional per-env override below)
environments:
  dev:
    aws_region: us-east-1
    # resource_prefix: myprefix        # optional override for this environment only
    cognito:
      initial_user:
        first_name: Media
        last_name: Lake
        email: your-admin@example.com   # ← set this to a mailbox you control
```

- Environment names are 1–4 lowercase letters (`dev`, `stg`, `prod`, `qa`, …).
- `resource_prefix` (2–10 lowercase alphanumerics, starting with a letter) drives all resource
  naming: `{resource_prefix}-{environment}-{name}` and the `/{prefix}/{env}/…` SSM paths. Set it
  globally, or override it per environment (useful for running several Media Lake instances in
  one account). If omitted, the value in `base-config.json` applies.
- There is **no password** in config. On deploy, `InitialUserStack` creates the user via
  Cognito `AdminCreateUser`; Cognito emails a **temporary password** using the invitation
  template in `base-config.json`. The user sets a real password on first login.
- Uncomment additional environments (`stg`, `prod`) to have them built as well.

### Settings hierarchy (highest priority wins)

| Priority | Source                                            | Purpose                                                                 |
| -------- | ------------------------------------------------- | ----------------------------------------------------------------------- |
| Lowest   | `infra/config/defaults.py`                        | Code defaults for infrastructure, Lambda, OpenSearch, etc.              |
| Medium   | `infra/base-config.json`                          | Shared base: fallback `resource_prefix` (`ml2`), infra sizing, Cognito email template |
| High     | `infra/config/environments/{env}/config.json`     | Per-environment overrides (e.g. dev uses 1 OpenSearch node)             |
| Highest  | `infra/deploy-config.yaml`                        | Environment list, region, `resource_prefix` (global + per-env), and Cognito `initial_user` |

The `resource_prefix` drives all resource naming (`{resource_prefix}-{environment}-{name}`).
Set it in `deploy-config.yaml` (per-environment override beats the global value, which beats
`base-config.json`).

Validate the merged config any time with:

```bash
make synth
```

## Deployment

There are two ways to deploy Media Lake:

- **Directly with the AWS CDK** (below) — best for development; you run `cdk`/`make` from your machine.
- **With the CloudFormation + CodePipeline templates in `cicd/`** (see
  [CloudFormation deployment (`cicd/`)](#cloudformation-deployment-cicd)) — a hands-off, in-account
  deploy that builds and runs the CDK for you, plus a matching teardown pipeline.

Media Lake deploys through the AWS CDK. The CDK app (`infra/app.py`) reads `deploy-config.yaml`
and synthesizes the full set of stacks for each configured environment.

### Configure your environments (`deploy-config.yaml`)

`infra/deploy-config.yaml` is the config file the CDK reads to know which environments to build,
their AWS regions, and each environment's initial Cognito admin user. It is **git-ignored** (it
holds an account-specific admin email), so create your own — the recommended way is the
interactive wizard:

```bash
make deploy-configure
```

The wizard:

- Runs **preflight checks**: verifies the AWS CLI and your credentials, shows the resolved
  account ID, and prints the exact `cdk bootstrap` command if the target region isn't
  bootstrapped yet (warnings only — nothing is changed in your account).
- Walks through the **resource naming prefix** and **each environment** (name, region,
  optional per-environment prefix override, initial admin user) with inline explanations
  and examples for every prompt.
- Covers **advanced options** (S3 config mode, enterprise SSO/federation — for federation it
  writes a documented template into the file to fill in later).
- Shows the full generated YAML for review, **validates it against the same Pydantic schema
  the CDK uses**, and backs up any existing `deploy-config.yaml` with a timestamp before
  writing.

Prefer to do it by hand? Copy the tracked template and edit it:

```bash
cp infra/deploy-config.example.yaml infra/deploy-config.yaml
```

Whichever way you create it, the key settings in `infra/deploy-config.yaml` are:

- Set `aws_region` per environment (the AWS **account** comes from your CDK credentials at deploy
  time, not this file).
- Set `resource_prefix` (global, with optional per-environment override) to control resource
  naming — `{prefix}-{environment}-{name}`. Falls back to `base-config.json` when omitted.
- Set `cognito.initial_user` (`first_name`, `last_name`, `email`) to a mailbox you control — the
  bootstrap admin's temporary password is emailed there.
- Optionally size the Neptune Serverless entity graph with a `neptune:` block: `profile: dev`
  (default; 1–8 NCU, writer only), `profile: production` (2.5–64 NCU, a reader in a second AZ,
  deletion protection), or `profile: custom` with every capacity, reader and backup field set.
  Individual fields override the chosen profile (see `infra/deploy-config.example.yaml`).
- Keep only the environments you want deployed uncommented; `make deploy` builds **every**
  environment listed. Environment names are 1–4 lowercase letters (e.g. `dev`, `prod`).
- Optional enterprise SSO/federation (SAML/OIDC IdPs) is documented inline in the template. OIDC
  client secrets are referenced from SSM/Secrets Manager, never inline.

> The CloudFormation deploy path (`cicd/medialake.yaml`, below) does **not** use this file — it
> generates its own `deploy-config.yaml` at build time from the stack parameters. You only create
> this file for direct CDK deploys.

### First-time setup (per AWS account/region)

```bash
# Bootstrap CDK in the target region AND in us-east-1 (one time per account)
cdk bootstrap aws://<ACCOUNT_ID>/<REGION>
cdk bootstrap aws://<ACCOUNT_ID>/us-east-1
```

> **Why us-east-1 whatever your region.** CloudFront's WAF WebACL (scope `CLOUDFRONT`) and the
> ACM certificate on a distribution can only exist in us-east-1. Each environment therefore gets a
> small `{prefix}-{env}-EdgeStack` in us-east-1 holding its own WebACL (plus its WAF log group
> `aws-waf-logs-{prefix}-{env}-cloudfront` and, optionally, a DNS-validated certificate). The UI
> stack reads the ARNs across regions at deploy time.

> `make deploy-configure` checks for this and prints the exact bootstrap command
> (with your account ID filled in) if the region isn't bootstrapped yet.

> **Lambda layers are built during the deploy.** `LayerBuildStack` triggers CodeBuild to build
> the shared and per-domain layers and publishes their ARNs to SSM; the stacks that use them
> depend on it, so one `cdk deploy --all` (or `make deploy`) builds them first, including on a
> new account. The layer build itself is documented in [layers/README.md](layers/README.md).

### Deploy

With the virtual environment from the Quick Start active (or `make venv`):

```bash
# Deploy all stacks for one environment
cdk deploy --all -c environment=dev

# Or: deploy every environment defined in deploy-config.yaml
make deploy
```

Before it builds any stack, the app prints the AWS account, the CLI region, the stack
synthesizer and the source revision it is deploying, so you can confirm the target first.

`make deploy` runs `cdk deploy --all --concurrency 3 --require-approval never`. Without a
selector the app builds stacks for every environment in `deploy-config.yaml`, across however
many regions they span.

**Target environments** with `-c environment` (comma-separated). Only those are synthesized, so
`--all` means "all of their stacks", including the us-east-1 EdgeStack:

```bash
cdk deploy --all -c environment=dev --require-approval never
```

**Custom domain and WAF** are per environment in `deploy-config.yaml`:

```yaml
environments:
  prod:
    aws_region: eu-west-1
    account_id: "123456789012"      # optional: only synthesized with this account's credentials
    cloudfront:
      waf:
        enabled: true               # default; each environment gets its own WebACL
        rate_limit_per_5min: 10000  # per source IP
        # web_acl_arn: arn:aws:wafv2:us-east-1:<acct>:global/webacl/<name>/<id>  # attach an existing ACL instead
      custom_domain:
        domain_name: app.example.com
        hosted_zone_id: Z1234567890ABC
        hosted_zone_name: example.com
        # certificate_arn: arn:aws:acm:us-east-1:...  # omit to have EdgeStack issue one (DNS-validated)
```

> Certificates and WebACL ARNs must be in `us-east-1` (CloudFront requirement); config load
> rejects anything else. The old global `-c custom_domain_name/hosted_zone_*/certificate_arn/web_acl_arn`
> context values are no longer accepted: the synth fails and names the `deploy-config.yaml` setting to use.

### Deploying without the CDK bootstrap roles (`use_cli_credentials`)

By default `cdk deploy` works through the IAM roles that `cdk bootstrap` creates
(`cdk-hnb659fds-*`). If your organization blocks those roles, deploy with your own
credentials instead:

```yaml
# infra/deploy-config.yaml (top level; applies to every environment)
deployment_options:
  use_cli_credentials: true
```

Every stack then uses the CDK `CliCredentialsStackSynthesizer`. Run `cdk bootstrap` anyway: this
mode still needs the bootstrap's staging S3 bucket and ECR repository. The identity you deploy
with must be allowed to create every resource Media Lake deploys. `make deploy-configure` asks
about this option, and the CloudFormation template exposes it as the `UseCliCredentials`
parameter.

### Deploying into an existing VPC (`network.existing_vpc`)

By default Media Lake creates its own VPC: 3 availability zones of public, private and
isolated subnets, two NAT gateways, VPC endpoints and a flow log. To deploy into a VPC you
already have, add a `network` block to the environment in `infra/deploy-config.yaml`:

```yaml
environments:
  dev:
    network:
      existing_vpc:
        vpc_id: vpc-0abc1234def567890
        private_subnet_ids: [subnet-0aaa..., subnet-0bbb...]   # 2 or 3, one per AZ
        # model_subnet_ids: [...]   # optional; Media Lake creates them when omitted
        # models_use_private_subnets: true   # optional; models share the private subnets
      endpoints: true               # true (default) | false | per service
      flow_logs: false              # default false
```

- **Private subnets** (2 or 3, in different AZs) need IPv4 internet egress through a NAT
  gateway, Transit Gateway, Cloud WAN, firewall or appliance. Internet gateway and VPC
  peering routes are rejected. The deploy checks the routes and network ACLs, then runs a
  short probe from each subnet, and fails within minutes, naming the subnet, if Media Lake
  could not work there.
- **Model subnets** run self-hosted models with no internet route. Supply isolated subnets
  (their own route table, only the local route), or omit them and Media Lake creates one per
  AZ from free /24 blocks of the VPC CIDR (`model_subnet_cidrs` or `model_subnet_mask`, /24
  to /28, to choose). A /28 leaves 11 usable addresses per AZ.
- **Models in the private subnets** (`models_use_private_subnets: true`, off by default) is
  for a VPC with no room for model subnets. Models then run in the private subnets, each /26
  or larger, and no model subnets or restricted model S3 endpoint are created. The model
  security group still allows only HTTPS to S3, but S3 access goes through the private
  subnets' own S3 endpoint (or internet egress), so only the model roles limit which buckets
  a model can reach.
- **VPC endpoints** (S3, DynamoDB, Secrets Manager, EventBridge, EventBridge V2): `true`
  creates every one, `false` none, or a mapping chooses per service. Set a service to `false`
  when the VPC already has that endpoint; the deploy fails with a clear message otherwise.
  Media Lake then uses your endpoint, so the deploy also fails when an interface endpoint's
  security group does not allow HTTPS from the private subnets, and warns when your endpoint
  has a custom endpoint policy, which must allow Media Lake's buckets, tables, secrets and
  event buses.
- **Additional VPC endpoints** are off by default; see
  [Additional VPC endpoints](#additional-vpc-endpoints-networkendpoints).
- **Cleanup** never deletes your VPC, subnets, route tables, NAT or internet gateways. It
  removes only the security groups, endpoints, model subnets and network interfaces Media
  Lake created in it.

Find the ids, and check the result before deploying:

```bash
make network-discover PROFILE=<aws-profile>                      # list VPCs
make network-discover VPC=vpc-0abc... PROFILE=<aws-profile>       # subnets + a suggested block
make validate-config PROFILE=<aws-profile>                        # check the whole config
```

`make deploy-configure` offers the same choices under **Advanced networking**, and the
CloudFormation route uses `cicd/medialake-advanced.yaml` (below).

Diagrams of this mode, the deploy-time checks and the egress your network must allow:
[Existing VPC mode](openwiki/concepts/network/existing-vpc.md).

### Additional VPC endpoints (`network.endpoints`)

The standard endpoints cover S3, DynamoDB, Secrets Manager and EventBridge. Calls from the
private subnets to every other AWS service leave through the NAT gateways (or your egress
route). Media Lake can create an interface endpoint for each of those services instead. They
are **off by default**, and work in a Media Lake-created VPC and in an existing one.

```yaml
environments:
  dev:
    network:
      endpoints: all            # every additional endpoint
```

```yaml
    network:
      endpoints:
        all: true               # every additional endpoint ...
        cost_explorer: false    # ... but these
        rekognition: false
```

```yaml
    network:
      endpoints:                # only these
        sqs: true
        kms: true
        sts: true
```

In an existing VPC the same mapping also holds the standard keys (`s3: false` and so on).

| Name | AWS service | Name | AWS service |
| ---- | ----------- | ---- | ----------- |
| `sqs` | SQS | `ssm` | SSM Parameter Store |
| `kms` | KMS | `scheduler` | EventBridge Scheduler |
| `sts` | STS | `location_maps` | Amazon Location maps |
| `step_functions` | Step Functions | `location_places` | Amazon Location places |
| `lambda_api` | Lambda | `rekognition` | Rekognition |
| `bedrock` | Bedrock control plane | `cloudwatch_logs` | CloudWatch Logs |
| `bedrock_runtime` | Bedrock runtime | `cloudwatch_metrics` | CloudWatch metrics |
| `bedrock_agent` | Bedrock knowledge bases | `sagemaker_runtime` | SageMaker runtime |
| `bedrock_agent_runtime` | Bedrock retrieval | `cloudformation` | CloudFormation |
| `bedrock_agentcore` | Bedrock AgentCore data plane | `tagging` | Resource Groups Tagging |
| `bedrock_agentcore_control` | Bedrock AgentCore control plane | `cost_explorer` | Cost Explorer |
| `bedrock_agentcore_gateway` | Bedrock AgentCore gateway | `ecr_api` | ECR API |
| `athena` | Athena | `ecr_docker` | ECR Docker registry |
| `glue` | Glue | `ecs` | ECS |
| `s3_tables` | S3 Tables | `ecs_agent` | ECS agent |
| `s3_vectors` | S3 Vectors | `ecs_telemetry` | ECS telemetry |

- **Cost.** AWS bills each interface endpoint per availability zone and per hour, plus data
  processed. Thirty-two endpoints in three zones is a real monthly charge; turn on what you
  need.
- **Regions.** An endpoint the Region does not offer is left out, and the synth prints a
  warning. Within a Region, the deploy places each endpoint only in the private subnets
  whose availability zone offers it.
- **Internet egress is still needed.** The platform's REST API is a public API, and
  third-party APIs called by pipelines are outside AWS. Neither has an endpoint.
- **Private DNS is VPC-wide.** Each endpoint answers its service's normal hostname for the
  whole VPC, and accepts HTTPS only from Media Lake's Lambda security group and private
  subnets. In a VPC you share with other workloads, their calls to the same service would
  be refused. Turn on only the ones that are safe there.
- **Existing endpoints.** If the VPC already has an endpoint with private DNS for a
  service, set that name to `false`; the deploy fails with a clear message otherwise.

What each endpoint is used for: [VPC and subnets](openwiki/concepts/network/vpc-and-subnets.md#additional-endpoints-off-by-default).

### Checking a config before deploying (`make validate-config`)

`make validate-config` loads `infra/deploy-config.yaml` through the CDK app's own config model,
then checks each environment against its account and region with read-only AWS CLI calls: the
account id, CDK bootstrap (including `us-east-1` for the edge stack), existing stacks with the
same prefix, the existing-VPC network checks, VPC, Elastic IP and Elemental Inference feed
quotas, the CloudFront certificate, hosted zone and WebACL, KMS keys, federation secrets and
the Bedrock model. It prints pass, warn, fail or skip per check, with the fix.

| Option | Meaning |
| --- | --- |
| `PROFILE=<name>` | AWS CLI profile; without it the CLI's default credentials apply. |
| `CONFIG=<file>` | Another config file (default `infra/deploy-config.yaml`). |
| `ENV=<env>` | One environment only (default: all). |
| `OFFLINE=1` | Config checks only, no AWS calls. |

It exits 0 when nothing failed, 1 when a check failed, and 2 for a usage or credentials error.
Both CloudFormation pipelines run it before `cdk deploy`.

### Inspect and tear down

```bash
make diff       # show a CloudFormation diff
make synth      # synthesize templates only
make destroy    # destroy all stacks (clears SSM cache first)
```

### CloudFormation deployment (`cicd/`)

Instead of running the CDK yourself, you can deploy (and later tear down) an entire instance with
the two CloudFormation templates in `cicd/`. They provision the pipeline/automation in the target
account and run the CDK for you.

| Template | Purpose |
| ------------------------------- | --------------------------------------------------------------------------------------------------------------------- |
| `cicd/medialake.yaml`           | **Deploy pipeline** — downloads a release from the public GitHub repository (or a source bundle from a presigned S3 URL), then runs a CodePipeline that bootstraps CDK and does `cdk synth` + `cdk deploy --all`. |
| `cicd/medialake-advanced.yaml`  | **Deploy pipeline, advanced** — the same pipeline plus the existing-VPC parameters below. |
| `cicd/medialake-cleanup.yaml`   | **Teardown** — a Step Functions state machine that deletes every CloudFormation stack (and orphaned resource) matching a resource prefix. |

By default the pipeline downloads the newest v2 beta release from the public GitHub repository
([aws-solutions-library-samples/guidance-for-medialake-on-aws](https://github.com/aws-solutions-library-samples/guidance-for-medialake-on-aws)),
so there is nothing to prepare: skip to step 2. The release is looked up again on every pipeline
run, so **Release change** in CodePipeline deploys the newest one (on beta 1, a Release change after
beta 3 is published deploys beta 3).

| `SourceVersion` | Deploys |
| --- | --- |
| `latest-beta` (default) | The newest `v2.X.Y-beta.N` tag. |
| `latest` | The newest `v2.X.Y` release tag (for GA). |
| an exact tag, e.g. `v2.0.0-beta.3` | That tag, on every run. |

The resolved tag is in the build log of the **Download** stage and in its `SOURCE_TAG` output
variable.

#### 1. Optional: generate a source-bundle presigned URL

To deploy code that is not a GitHub release (your own branch, for example), set
`SourceType=S3PresignedURL` and pass a presigned S3 URL. Zip your checkout, upload the zip to a bucket you own, and presign it:

```bash
git archive --format=zip -o medialake-source.zip HEAD
aws s3 cp medialake-source.zip s3://<your-bucket>/medialake-source.zip --profile <aws-profile>
aws s3 presign s3://<your-bucket>/medialake-source.zip --expires-in 604800 --profile <aws-profile>
```

`git archive` packages the last commit, so commit your changes first. Pass the printed URL as the
`S3PresignedURL` parameter below, together with `SourceType=S3PresignedURL`. The URL above is valid
for 7 days (`--expires-in` is in seconds; role sessions can end it sooner).

#### 2. Deploy the pipeline

`cicd/medialake.yaml` takes its configuration as CloudFormation **stack parameters** — there is no
config file to create here, because the pipeline generates its own `infra/deploy-config.yaml` at
build time from these values.

The template is meant to be uploaded in the CloudFormation console: **Create stack** →
**With new resources** → **Upload a template file**, choose `cicd/medialake.yaml`, then fill in the
grouped parameter form. Acknowledge the IAM capabilities on the last page.

You can also deploy from the CLI:

```bash
aws cloudformation create-stack \
  --stack-name medialake \
  --template-body file://cicd/medialake.yaml \
  --capabilities CAPABILITY_NAMED_IAM \
  --parameters \
    ParameterKey=DeploymentName,ParameterValue=ml2 \
    ParameterKey=InitialUserEmail,ParameterValue=admin@example.com \
    ParameterKey=InitialUserFirstName,ParameterValue=Media \
    ParameterKey=InitialUserLastName,ParameterValue=Lake \
    ParameterKey=MediaLakeEnvironmentName,ParameterValue=dev \
    ParameterKey=OpenSearchDeploymentSize,ParameterValue=small \
    ParameterKey=NeptuneProfile,ParameterValue=dev \
  --region us-east-1 --no-cli-pager
```

For a presigned bundle, add `ParameterKey=SourceType,ParameterValue=S3PresignedURL` and
`ParameterKey=S3PresignedURL,ParameterValue='<presigned-url-from-step-1>'`. Single-quote the
presigned URL — it contains `&` and `?`.

| Parameter | Description |
| --- | --- |
| `DeploymentName` | Resource prefix (2–10 lowercase alphanumerics, e.g. `ml2`); drives all naming. |
| `SourceType` | Optional, default `GitHub`. `S3PresignedURL` downloads the ZIP behind `S3PresignedURL` instead. |
| `SourceVersion` | Optional, default `latest-beta`. GitHub release to deploy: `latest-beta`, `latest` or an exact tag (see the table above). |
| `GitHubRepository` | Optional. Public `owner/name` repository to download from. Default `aws-solutions-library-samples/guidance-for-medialake-on-aws`. |
| `S3PresignedURL` | Presigned URL to the source-bundle ZIP (from step 1). Required only when `SourceType` is `S3PresignedURL`. |
| `InitialUserEmail` | Email for the initial Cognito admin user (a mailbox you control). Required unless `ExternalConfigS3Uri` is set; an email in that file wins. |
| `InitialUserFirstName` / `InitialUserLastName` | Display name for the initial admin user. Required unless `ExternalConfigS3Uri` is set; a name in that file wins, field by field. |
| `MediaLakeEnvironmentName` | Environment name, 1–4 lowercase letters (e.g. `dev`, `prod`). |
| `OpenSearchDeploymentSize` | `small` (1 node), `medium` (2 nodes), or `large` (3 nodes). A domain spans as many Availability Zones as it has nodes and is placed in exactly that many private subnets, one per zone, even when the VPC has more. |
| `NeptuneProfile` | Entity graph sizing: `dev` (1–8 NCU, writer only, single AZ) or `production` (2.5–64 NCU, a reader in a second AZ, 14-day backups, deletion protection). |
| `Reframe` | Optional, default `Enabled`. `Disabled` turns social reframing and smart crop off: no Reframe button, no reframe default pipelines, and no MediaConvert queues (jobs run on the account's `Default` queue). For an account where `mediaconvert:CreateQueue` or Elemental Inference is not allowed. |
| `LambdaReservedConcurrency` | Optional, default `Enabled`. `Disabled` turns every Lambda concurrency reservation off, for an account whose unreserved concurrency is already consumed from outside this deployment. |
| `ApiProvisionedConcurrency` | Optional, default `default` (none). Warm instances per API Lambda, `0`–`100`; billed continuously. |
| `AuthorizerProvisionedConcurrency` | Optional, default `default` (5). Warm instances of the API custom authorizer, `0`–`100`. Never reserved by default. |
| `ConfigOverrides` | Optional. JSON object deep-merged into the Media Lake configuration, default `{}`. Its keys win over every other setting, including the `deploy-config.yaml` sections the pipeline writes. Use it for settings without a parameter, e.g. a per-function reservation, `{"infrastructure":{"lambda":{"reserved_concurrency":{"functions":{"dlq-escalator":5}}}}}`, or a smaller per-sync intake reservation for an account that can reserve little Lambda concurrency, `{"connector_sync":{"intake_reserved_concurrency":1}}`. The pipeline writes it to `environments.<env>.config_overrides` in `deploy-config.yaml`. Lists replace. Unknown keys fail the synth. |
| `ExternalConfigS3Uri` | Optional. `s3://bucket/key` of a `deploy-config.yaml` document applied over everything the pipeline sets, `ConfigOverrides` included: its values win on every setting, among them the resource prefix, Region, account and the initial user. See [External deploy config from S3](#external-deploy-config-from-s3). |
| `ExternalConfigVersionId` | Optional. The object version to apply. Empty reads the current version and records its id. |
| `ExternalConfigBucketOwner` | Optional. 12-digit account that must own the bucket; empty means the deploy account. |
| `ExternalConfigAllowPrefixChange` | Optional, default `false`. The deploy stops when the external file moves the prefix away from one that is already deployed, because that deploys a second Media Lake and leaves the first running. `true` allows it. |
| `UseCliCredentials` | Optional, default `false`. `true` makes the pipeline deploy with its own CodeBuild role instead of the CDK bootstrap roles, for accounts where those roles are blocked (see [Deploying without the CDK bootstrap roles](#deploying-without-the-cdk-bootstrap-roles-use_cli_credentials)). |
| `WaitForDeployment` | Optional, default `false`. `true` keeps the stack in `CREATE_IN_PROGRESS` until the pipeline has deployed Media Lake, and fails it if the deploy fails or takes longer than 4 hours — for automation that needs a usable deployment when the stack completes. |

### External deploy config from S3

Keep a deploy config in S3 and have every deploy apply it. The file has the shape of
`infra/deploy-config.yaml`, and its values win over the local file, the pipeline
parameters and `ConfigOverrides`, on every setting:

```yaml
resource_prefix: mlprod            # wins over DeploymentName
environments:
  prod:                            # must be the environment being deployed
    aws_region: eu-west-1
    neptune:
      profile: production
    cognito:
      initial_user:                # each field falls back to the parameters
        email: media-admins@example.com
```

- The initial user's email, first name and last name each come from the file when it sets
  them, else from the `InitialUser*` parameters (or the local file). A field set nowhere
  stops the deploy.
- The file cannot add an environment, and an empty value (`key:` with nothing after it) is
  refused, because it would blank the setting.
- The deploy stops on any read or validation error. It never falls back to the local file.
- Changing the prefix of a deployed environment stops the deploy unless allowed, because a
  new prefix deploys a second Media Lake next to the first.
- The build log names the changed settings, never their values. SSM
  `/{prefix}/{env}/source/external-config` records the object, version and SHA-256 applied.

Keep the bucket private, versioned and encrypted, and limit who can write the object: its
writers control the deployment. Put no secrets in it; reference SSM or Secrets Manager.

Pipeline: set `ExternalConfigS3Uri` (and optionally `ExternalConfigVersionId`). Local:

```bash
make resolve-config EXTERNAL=s3://<bucket>/<key> DRY_RUN=1   # preview the changed settings
make deploy EXTERNAL_CONFIG=s3://<bucket>/<key>               # resolve, then deploy
```

`make deploy` writes `infra/deploy-config.effective.yaml` and leaves `infra/deploy-config.yaml`
as it was. To run other targets against the effective file,
`export MEDIALAKE_DEPLOY_CONFIG=$PWD/infra/deploy-config.effective.yaml`.

**Existing VPC.** Use `cicd/medialake-advanced.yaml` instead. It takes every parameter above
plus an **Advanced Networking** group:

| Parameter | Description |
| --- | --- |
| `ExistingVpcId` | VPC to deploy into. Empty (default) = Media Lake creates its own VPC and the parameters below are ignored. |
| `PrivateSubnetIds` | 2 or 3 private subnets with internet egress, one per AZ, comma-separated. |
| `ModelSubnetIds` | Optional isolated subnets for runtime models, one per AZ. Empty = Media Lake creates them. |
| `ModelSubnetCidrs` | Optional CIDRs for the model subnets Media Lake creates. Empty = free /24 blocks. |
| `VpcEndpoints` | `All` (default), `None`, or `Custom` to use the per-service `S3Endpoint`, `DynamoDbEndpoint`, `SecretsManagerEndpoint`, `EventBridgeEndpoint` and `EventBridgeV2Endpoint` (`Create` / `Skip`). |
| `AdditionalVpcEndpoints` | `None` (default), `All`, or `Custom`. The [additional VPC endpoints](#additional-vpc-endpoints-networkendpoints), in a created or an existing VPC. |
| `AdditionalVpcEndpointList` | Comma-separated endpoint names. With `All` these are skipped; with `Custom` only these are created. |
| `VpcFlowLogs` | `true` adds a flow log to the VPC. Default `false`. |

Run `make network-discover` and `make validate-config` (see [Deploying into an existing
VPC](#deploying-into-an-existing-vpc-networkexisting_vpc)) before creating the stack. The pipeline
runs the same validation before it deploys.

> Edit `cicd/medialake-advanced.yaml` only. `cicd/medialake.yaml` is generated from it:
> `python3 scripts/build-cicd-templates.py` (a test fails when they differ).

Once the stack is created, the pipeline runs automatically: it downloads the bundle, bootstraps
CDK, and deploys all stacks. Track progress in the CodePipeline console — the stack's `PipelineUrl`
output links straight to it.

> Media Lake 2.0 supports new deployments only. To move to a new release, deploy it as a new
> stack with its own `DeploymentName`; in-place upgrades of an existing deployment are not
> supported yet.

### Tearing down with the cleanup pipeline (`cicd/medialake-cleanup.yaml`)

> ⚠️ **Destructive and irreversible.** The cleanup state machine deletes **every** CloudFormation
> stack whose name starts with the given prefix, then sweeps orphaned resources with that prefix
> (S3 buckets, Lambdas, VPCs, OpenSearch domains, Cognito pools, and more). Only run it against an
> instance you intend to permanently destroy, and double-check the prefix first.

Deploy the cleanup stack once (it creates the Lambdas + Step Functions state machine). The template
is larger than the 51,200-byte limit for `aws cloudformation create-stack --template-body`, so
upload it in the CloudFormation console: **Create stack** → **Upload a template file**, choose
`cicd/medialake-cleanup.yaml`, name the stack (for example `mlcleanup`), and acknowledge the IAM
capabilities. From the CLI, upload the file to an S3 bucket you own and pass
`--template-url https://<bucket>.s3.<region>.amazonaws.com/<key>` instead.

The optional `CleanupTimeout` parameter (default `600` seconds) sets how long a stuck stack gets
clean-delete retries before being force-deleted.

The optional `KeepBuckets` parameter (comma-separated bucket names, default empty) lists buckets
the sweep never empties or deletes. The sweep deletes every bucket whose name starts with the
prefix, so list your source-bundle or template bucket here if its name starts with the prefix.

Run it by starting a state-machine execution with the prefix to remove. The `prefix` is required;
the execution fails without it:

```bash
# Grab the state machine ARN from the stack outputs
SM_ARN=$(aws cloudformation describe-stacks \
  --stack-name mlcleanup \
  --query "Stacks[0].Outputs[?OutputKey=='StateMachineArn'].OutputValue" \
  --output text --region us-east-1 --no-cli-pager)

# Start the cleanup for prefix "ml2"
aws stepfunctions start-execution \
  --state-machine-arn "$SM_ARN" \
  --input '{"prefix": "ml2"}' \
  --region us-east-1 --no-cli-pager
```

Run the cleanup in the environment's **own** region. An environment outside us-east-1 also has a
`{prefix}-{env}-EdgeStack` in us-east-1; the final sweep deletes it (after the UI stack is gone)
because it is tagged `media_lake_home_region=<that region>`. A us-east-1 run never deletes another
region's EdgeStack, even with the same prefix.

The stack's `StateMachineConsoleUrl` output opens the run in the Step Functions console, where you
can watch each stack drain in dependency order. The execution loops until all matching stacks and
orphaned resources are gone (bounded by an internal iteration cap of roughly an hour).

## Deployment Validation

1. In the CloudFormation console (or `aws cloudformation list-stacks`), check that every stack
   named `<resource_prefix>-<environment>-…` is `CREATE_COMPLETE` or `UPDATE_COMPLETE`. With the
   `cicd/` templates, the CodePipeline run linked from the `PipelineUrl` output must also succeed.
2. Run the smoke check, which asks every service to test itself and reports anything degraded:

   ```bash
   make post-deploy-check ENVIRONMENT=<environment>        # add PROFILE=<aws-profile> if needed
   ```

   Add `STRICT=1` to fail on degraded or unknown results as well as errors.
3. Open the `<resource_prefix>-<environment>-UIStack` stack's **Outputs**. `DeploymentInstructions`
   holds the URL of the web application.
4. Check the mailbox you set as the initial admin user for the invitation email with your
   temporary password.

## Running the Guidance

1. **Sign in.** Open the web application URL, sign in with the initial admin user's email and
   temporary password, and choose a new password.
2. **Get oriented.** The first time you open a workspace, a welcome dialog offers a three-minute
   tour, the setup checklist, sample data and the user guide. Every option stays available under
   **Help** (the **?** in the top bar). See [Getting started](frontend/user-guide/11-getting-started.md).
3. **Connect storage.** Add an S3 connector so Media Lake can ingest the media in a bucket you own,
   including what is already there. See [Storage and integrations](frontend/user-guide/20-storage-and-integrations.md).
4. **Add service credentials** for the AI providers your pipelines call, under the same page.
5. **Process media.** Install a pipeline from the template catalog, open it on the canvas, deploy
   it, and run it on an asset. See [Your first pipeline](frontend/user-guide/02-first-pipeline.md).
6. **Find and organize.** Search across assets and entities, group assets into collections, and
   review them with your team. See [Assets](frontend/user-guide/12-assets.md),
   [Search](frontend/user-guide/13-search.md) and [Collections](frontend/user-guide/14-collections.md).
7. **Invite your team** and give them permissions. See
   [Users, teams and permissions](frontend/user-guide/21-users-teams-permissions.md).

## Next Steps

- Read the [user guide](frontend/user-guide/index.md) for the canvas, triggers, connecting
  pipelines, the assistant and agents, and platform administration.
- Build your own pipeline nodes, templates, models or connectors: each family under
  `extensions/` has an `AUTHORING.md`, starting with [extensions/README.md](extensions/README.md).
- Learn how the platform works in the [knowledge base](openwiki/index.md) before changing it,
  and see [CONTRIBUTING.md](CONTRIBUTING.md) to propose a change.

## Cleanup

> ⚠ Removing a deployment deletes its stacks and the data they hold. Media you connected through
> an S3 connector stays in your own bucket.

- Deployed with the CDK: run `make destroy` (see [Inspect and tear down](#inspect-and-tear-down)).
- Deployed with the `cicd/` templates, or to remove every resource that carries a prefix: use the
  [cleanup pipeline](#tearing-down-with-the-cleanup-pipeline-cicdmedialake-cleanupyaml).

Then delete the CDK bootstrap stack (`CDKToolkit`) in each Region only if nothing else in the
account uses it.

## Local Frontend Development

The frontend reads runtime config (Cognito IDs, API + WebSocket endpoints) from SSM parameters
created by a deployment. After deploying:

```bash
# Pull env vars from SSM (dev) and start the Vite dev server
make dev
```

Other helpers:

```bash
make setup-frontend-env     # only refresh frontend/.env from SSM
make fetch-aws-exports ENV=dev   # download aws-exports.json from the UI bucket
```

See `scripts/setup-frontend-env.sh` for the full SSM parameter mapping and troubleshooting.

## Makefile Commands

| Command                  | Description                                                  |
| ------------------------ | ------------------------------------------------------------ |
| `make setup`             | Full dev setup (dependencies + pre-commit hooks)             |
| `make venv`              | Install the CDK app's Python dependencies into `infra/.venv` |
| `make deploy-configure`  | Interactive wizard: create `infra/deploy-config.yaml`        |
| `make validate-config`   | Check a config and the target account before deploying      |
| `make network-discover`  | Find VPC and subnet ids for `network.existing_vpc`           |
| `make install`           | Install Python (`uv`/pip) and frontend (`pnpm`) dependencies |
| `make dev`               | Set up frontend env from SSM and start the Vite dev server   |
| `make test`              | Run all tests (infra pytest + frontend + shared-node)        |
| `make test-scope`        | Run only the suites your current changes touch               |
| `make lint`              | Run linters (ruff + eslint)                                  |
| `make format`            | Format code (ruff + prettier)                                |
| `make build`             | Build the frontend                                           |
| `make synth`             | Synthesize CloudFormation templates                          |
| `make diff`              | Show a CDK diff                                              |
| `make deploy`            | Deploy all CDK stacks                                        |
| `make destroy`           | Destroy all CDK stacks (clears SSM cache first)              |
| `make fetch-aws-exports` | Download `aws-exports.json` from the deployed UI bucket      |

> Add `PROFILE=<name>` to any AWS/CDK target to use a named AWS profile, e.g.
> `make deploy PROFILE=<aws-profile>`.

## Project Structure

```
.
├── frontend/                 # React 19 app (Vite, TypeScript, Tailwind, RAC)
│   └── src/
│       ├── features/         # Feature modules
│       ├── shared/           # Cross-feature components, hooks, Ky API client
│       ├── routes/           # TanStack Router file-based routes
│       └── i18n/locales/     # en + fr translations
│
├── backend/                  # Domain Lambda service packages
│   └── src/{domain}/
│       ├── api/handler.py    # REST proxy Lambda (handler() entry)
│       ├── workers/          # Background Lambdas
│       ├── domain/           # Pure Python (no AWS imports)
│       └── infra/            # AWS adapters (DynamoDB, OpenSearch, Neptune)
│
├── infra/                    # AWS CDK (Python)
│   ├── app.py                # CDK app entry — builds stacks for every environment
│   ├── constants/            # Centralized resource names / SSM paths
│   ├── deploy-config.example.yaml  # Template for deploy-config.yaml (git-ignored; created by make deploy-configure)
│   ├── base-config.json      # Shared base config (fallback resource_prefix, infra sizing)
│   ├── config/               # ConfigManager + 3-layer config hierarchy
│   ├── stacks/               # Stack definitions
│   └── constructs/           # Reusable CDK constructs (LambdaFactory, SearchPlatform, …)
│
├── layers/                   # Shared + per-domain Lambda layers (CodeBuild)
├── extensions/               # Versioned connectors, pipeline nodes, templates, models, images
├── cicd/                     # CloudFormation + CodePipeline deployment templates
├── scripts/                  # Setup, deploy, and utility scripts
├── Makefile                  # Common commands
└── cdk.json                  # CDK configuration
```

## Development

### Pre-commit Hooks

This project uses pre-commit hooks for code quality and security. Hooks are **automatically
installed** by `make setup` (or `./scripts/setup-local.sh`).

**Runs on every commit:** Ruff (lint + format), ESLint + Prettier + TypeScript, mypy,
security scanning (gitleaks, Bandit, detect-aws-credentials), Lambda security/packaging checks,
i18n key sync, and CDK constants validation.

**Manual commands:**

```bash
pre-commit run --all-files        # run all hooks on all files
pre-commit run ruff --all-files   # run a specific hook
make install-hooks                # reinstall hooks
make check-hooks                  # verify hooks are installed
```

**Optional pre-push checks:**

```bash
PRE_COMMIT_RUN_TESTS=1 git push       # run tests on push
PRE_COMMIT_RUN_CDK_NAG=1 git push     # run cdk-nag compliance checks
```

Commit messages follow [Conventional Commits](https://www.conventionalcommits.org/)
(`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, …).

### Testing

Start with the scoped runner. It maps your changed paths to the narrowest suites
that cover them and prints the plan before executing, so the usual iteration loop
costs seconds instead of the ~10-15 minutes a full `make test` takes:

```bash
make test-scope              # only the suites your uncommitted changes touch
make test-scope LIST=1       # print the plan, run nothing
make test-scope SINCE=main   # everything on this branch
make test-scope LINT=1       # also lint just the changed files
```

Run the full suites at a boundary — a finished feature, a change that crosses a
contract, or before submitting a change:

```bash
make test            # everything
make test-infra      # infra pytest only (two invocations: tests/ + the OpenSearch provisioner suite)
make test-frontend   # frontend vitest only
```

Infra's development environment is `infra/.venv`, built from `infra/uv.lock` by
`make test-setup` (`uv sync --extra dev`). Tests and ruff run through
`uv run --extra dev`, because the test and lint toolchain lives in that `dev` extra and
a plain `uv run` does **not** install an extra; without it the OpenSearch provisioner
suite fails collection with `ModuleNotFoundError: opensearchpy`.

The CDK app itself (`cdk.json`: `python3 infra/app.py`) needs only
`infra/requirements.txt`, which lists the same runtime dependencies as
`[project].dependencies` in `infra/pyproject.toml` with lower bounds
(`infra/tests/test_requirements_parity.py` keeps the two equal). `make` targets put
`infra/.venv/bin` first on `PATH` unless a virtualenv is already active.

```bash
cd infra && uv run --extra dev pytest tests/
cd infra && uv run --extra dev pytest constructs/data/opensearch/provisioner/tests
cd infra && uv run --extra dev ruff check .
```

## Documentation

- [User guide](frontend/user-guide/) — using Media Lake, including the pipeline node reference
- [Knowledge base](openwiki/index.md) — how the system works: domains, events, contracts, runbooks
- [Network documentation](openwiki/concepts/network/overview.md) — VPC, subnets, security groups, ports and traffic flows
- [Lambda Layer Build System](layers/README.md)
- [Deployment templates](cicd/) — `cicd/medialake.yaml`, `cicd/medialake-advanced.yaml` and `cicd/medialake-cleanup.yaml`
- [Changelog](CHANGELOG.md)

## FAQ, Known Issues, and Additional Considerations

- **No upgrade from Media Lake 1.x.** Media Lake 2.0 is a separate deployment; deploy it alongside
  or instead of 1.x. See the note at the top of this page.
- **Each beta is a new deployment.** Betas can change APIs, configuration and stored data; deploy a
  new beta with its own resource prefix rather than updating an existing one.
- **Service quotas.** Media Lake relies on Lambda, Step Functions, DynamoDB, OpenSearch, S3 and
  CodeBuild. Large ingests can reach the account's default quotas; monitor them and request
  increases where needed.
- **Feedback and known issues** are tracked in
  [GitHub Issues](https://github.com/aws-solutions-library-samples/guidance-for-medialake-on-aws/issues).
  For Media Lake 1.x, use the `main` branch.

## Contributing and security

Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md) for how a pull
request is reviewed, merged and credited. To report a security issue, follow
[SECURITY.md](SECURITY.md) rather than opening a public issue.

## Code of Conduct

See [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## License

This project is licensed under the MIT No Attribution License (MIT-0); see
[LICENSE.txt](LICENSE.txt). Third-party components, including the machine learning models it can
install, are listed with their own licenses in [NOTICE.txt](NOTICE.txt).

## Notices

Customers are responsible for making their own independent assessment of the information in this
Guidance. This Guidance: (a) is for informational purposes only, (b) represents AWS current product
offerings and practices, which are subject to change without notice, and (c) does not create any
commitments or assurances from AWS and its affiliates, suppliers or licensors. AWS products or
services are provided "as is" without warranties, representations, or conditions of any kind,
whether express or implied. AWS responsibilities and liabilities to its customers are controlled by
AWS agreements, and this Guidance is not part of, nor does it modify, any agreement between AWS and
its customers.

## Authors

- Robert Raver
- Joao Seike
