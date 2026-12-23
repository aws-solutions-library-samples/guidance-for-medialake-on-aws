---
type: Platform Concept
title: Private deployment
description: One switch, network.private_deployment, that takes the REST API and the web UI off the public internet together, what it builds, and what stays public.
status: draft
id: concept-network-private-access
---

# Private deployment

Source: `infra/config/models/network_models.py` (`PrivateDeploymentConfig`),
`infra/constructs/core/private_access.py`, `infra/constructs/edge/private_ui.py`,
`infra/constructs/edge/rest_api.py`, `infra/constructs/compute/lambda_factory.py`
(`_vpc_config_for`), `infra/stacks/core_stack.py` (`_create_private_access_endpoints`),
`infra/stacks/user_interface_stack.py`, `infra/deploy-config.example.yaml`.

One switch under `network`, off by default. With it off, nothing here exists and the
synthesized templates are the same as without this feature.

| `network.private_deployment` | REST API | Web UI | Real-time WebSocket |
|---|---|---|---|
| Off (default) | A public regional API | CloudFront serves it from S3 | Deployed |
| On | A PRIVATE API Gateway API, reached only through an `execute-api` interface endpoint in the private subnets | An internal Application Load Balancer serves it from S3 through an S3 interface endpoint. There is no CloudFront distribution | Not deployed. The web app polls |

## Why one switch

The API and the UI cannot be made private one at a time. Earlier versions had two
settings, `private_api` and `private_ui`; both combinations of one without the other
are broken, so they were merged.

| Combination | What breaks |
|---|---|
| Private API, public UI | The page loads from CloudFront, and every API call fails. CloudFront is outside the VPC and a private API answers only through its endpoint inside it |
| Private UI, public API | Found by testing (2026-12-17). The browser must call the API from another origin: the API's CORS refuses the site, and the media cookies land on the API's host instead of the site's, so sign-in and `/media/*` fail |

```mermaid
flowchart LR
    user(["Browser on a private network"])
    alb["Internal ALB<br/>TLS, WAF"]
    s3ep["S3 interface endpoint"]
    ui[("UI bucket")]
    apiep["execute-api interface endpoint"]
    api["REST API, PRIVATE"]
    gate["Media gate Lambda"]
    acep["bedrock-agentcore interface endpoint"]
    user -->|"TCP 443"| alb
    alb -->|"files, / and app routes"| s3ep
    s3ep --> ui
    alb -->|"/v1/*"| apiep
    apiep --> api
    alb -->|"/media/*"| gate
    alb -->|"/runtimes/*"| acep
```

## Configuration

```yaml
network:
  private_deployment:
    enabled: true
    domain_name: medialake.corp.example.com
    certificate_arn: arn:aws:acm:us-east-1:123456789012:certificate/...
    allowed_cidrs: [10.20.0.0/16]      # networks that may reach the load balancer
    hosted_zone_id: Z0123456789ABCDEFGHIJ   # optional, a private zone
    hosted_zone_name: corp.example.com
mcp_access:
  enabled: false                       # required
```

It works with a Media Lake-created VPC and with `network.existing_vpc`.

It is refused unless: `domain_name`, `certificate_arn` and `allowed_cidrs` are set; the
certificate is in the environment's Region (a load balancer cannot use a us-east-1
certificate from elsewhere); `mcp_access.enabled` is `false`; and
`cloudfront.custom_domain` is unset. A range of `/0` is refused.

`allowed_cidrs` open the load balancer only. Browsers and clients on those networks
call the API through the load balancer's `/v1` rule. The `execute-api` endpoint itself
admits the VPC only.

`domain_name` must be under a public top-level domain. It does not have to resolve
publicly. The UI domain is registered with AgentCore Identity as an OAuth return URL, and
that service refused `https://<name>.internal/oauth/callback` with "Invalid redirect
url" on a test deploy, which failed the stack update. `internal`, `local`, `localhost`,
`lan`, `home`, `corp` and `test` are refused at config time; only `internal` was measured.

### Why the bucket is not named after the domain

The AWS post names the bucket after the site. Media Lake does not, on purpose. Every
wildcard S3 grant in the platform (a connector or a pipeline node that may write "any
bucket") excludes the platform's own buckets by name pattern
(`constants.PlatformBuckets`). A bucket named after a domain falls outside that pattern,
so such a role could write the UI. The guard tests in
`infra/tests/stacks/test_platform_bucket_wildcard_grants.py` failed on exactly this.
Rewriting `Host` at the load balancer gives the same result with the bucket still
protected, and removes two limits of the post's form: the name being free in the global
bucket namespace, and its 63-character length.

## The private API

- `CoreStack` creates an `execute-api` interface endpoint with private DNS **off**. With
  it on, nothing in the VPC could reach the default name of any public API Gateway API
  in the Region, which is why `execute-api` is not in the additional endpoints. It sits
  behind the shared endpoint security group: the Media Lake Lambdas and the private
  subnets (where the load balancer lives).
- `ApiStack` builds the API as `PRIVATE` with that endpoint. The resource policy allows
  `execute-api:Invoke` and denies it when `aws:SourceVpce` is not that endpoint. The
  methods keep the custom authorizer; the principal is `*` because the policy's job is
  the network condition.
- Callers keep the API's usual URL, `https://<api-id>.execute-api.<region>.amazonaws.com/v1`.
  `ApiStack` creates a private hosted zone for exactly that one name and aliases it to
  the endpoint (`alias_private_api_host`). This is the option AWS documents for keeping
  public APIs reachable from the VPC. No caller, URL builder or SSM parameter changes.
- The name must be the usual one. Every service caller binds its identity proof to the
  API by the first label of the host it calls (`caller_proof`, ten copies, some in
  published connector and node versions). On the first deploy the endpoint-specific
  name, `<api-id>-<vpce-id>`, made STS refuse every proof and every service call got 401.
- Every function that is handed the API's URL is attached to the core VPC.
  `LambdaFactory` decides this from the variable names in
  `EnvVars.API_ADDRESS_ENV_KEYS`; six direct `lambda_.Function` sites (three
  notification bridges, the face-index seed, and the two hydration functions) and the
  connector liveness probe call `private_api_vpc_kwargs` or `private_api_vpc_config`.
  The functions connectors and pipelines create at run time join the VPC too
  (`shared_utilities.runtime_network`); redeploy existing pipelines after turning the
  switch on so their functions follow.
- A moved function that brings its own execution role (a shared permission class) also
  gets `AWSLambdaVPCAccessExecutionRole` on that role
  (`grant_network_interface_access`). CDK adds it only to roles it creates; without it
  the function fails to create with "The provided execution role does not have
  permissions to call CreateNetworkInterface on EC2".
- A private API verifies the SigV4 signature of service calls, which the public API's
  custom-authorized methods did not. Two callers that signed a request one way and sent
  it another were refused with 403 `INVALID_SIGNATURE` until fixed
  (`shared_utilities.service_signing`, the entity service's link-snapshot call).
- Every stack of the environment then depends on `CoreStack`, because the VPC ids come
  from SSM at deploy time.
- WAF is not attached to a private API (the load balancer has its own). Whether it can
  attach to a private stage was not checked.
- Password reset has no CloudFront to add `X-Origin-Verify`; it accepts a request that
  arrived through the API's VPC endpoint instead (`shared_utilities.origin_verify`).

## The private UI

This is the AWS pattern in
[Hosting Internal HTTPS Static Websites with ALB, S3, and PrivateLink](https://aws.amazon.com/blogs/networking-and-content-delivery/hosting-internal-https-static-websites-with-alb-s3-and-privatelink/).

| Part | What it is |
|---|---|
| UI bucket | Keeps its platform name. SSE-S3, not KMS: the load balancer's requests are unsigned. Block Public Access stays on |
| `Host` header | S3 reads the bucket from `Host`. Every S3 rule rewrites `Host` to the bucket's own name, `<bucket>.s3.<region>.amazonaws.com`. The AWS post names the bucket after the domain instead, because a load balancer could not rewrite `Host` when it was written |
| Bucket policy | `s3:GetObject` for `*` with `aws:SourceVpce` equal to the S3 interface endpoint. An allow with a condition, not a public grant |
| S3 interface endpoint | Created by `CoreStack`, private DNS off, its own security group (80 and 443 from the private subnets). The S3 gateway endpoint stays, for everything else |
| Load balancer | Internal, in the private subnets. Ingress only from `allowed_cidrs` on 80 and 443. Port 80 redirects to 443. TLS policy `RECOMMENDED_TLS`. Idle timeout 15 minutes, for the AI assistant's stream |
| Targets | The endpoints' network interface addresses. A custom resource reads them with `ec2:DescribeNetworkInterfaces` |
| Health check | Port 80 on S3, any answer below 500. A connectivity check only, as the AWS post says |
| File rules | A path that ends in a web-asset extension, or starts with `/downloads/` or `/.well-known/`, goes to S3 as it is. Every other path is rewritten to `/index.html`. This is the same list as the CloudFront function's, and a test keeps them equal. There is no `/assets/*` rule: `/assets/<id>` is a page of the app |
| `/v1/*` | Forwards to the API endpoint's addresses and rewrites `Host` to the API's usual name, `<api-id>.execute-api.<region>.amazonaws.com` |
| `/media/*` | The media gate Lambda. It does the signed-cookie check CloudFront does in public mode and returns the object from the Derived or Display bucket in pieces of at most 700 KB (the load balancer's Lambda reply limit is 1 MB) |
| `/runtimes/*` | The AI assistant's stream. Forwards to a `bedrock-agentcore` interface endpoint; the agents API names the site as the stream origin |
| Service-linked roles | `CoreStack` asks for the load balancer's and the two AgentCore network roles, which a fresh account does not have |
| WAF | A regional web ACL with the same AWS managed baseline and rate limits as the CloudFront ACL |
| Response headers | HSTS, `X-Content-Type-Options`, `X-Frame-Options`, the same content security policy as CloudFront, and no `Server` header. The load balancer cannot set `Referrer-Policy`, `Permissions-Policy` or `X-XSS-Protection` |
| DNS | Optional alias record in a Route 53 zone you name. Otherwise point `domain_name` at the load balancer yourself |

`EdgeStack` (the us-east-1 CloudFront web ACL and certificate) is not created. The
CodeBuild project still builds and uploads the UI; it skips the CloudFront invalidation.

## The AI assistant

The agent runtimes run in the VPC, because they call the agents API themselves. The
gateway's OpenAPI targets reach the API through a managed VPC Lattice private endpoint
whose routing domain is the `execute-api` endpoint; the resource gateway has its own
security group (the VPC's default group has no outbound rule, and every tool call hung
without one). The browser's stream goes to the site's `/runtimes/*`.

## No WebSocket

An API Gateway WebSocket API cannot be private, so `WebsocketTransportStack` is left out
of the app and the web app is built with no WebSocket endpoint. Every live surface polls
instead while the socket is not connected: notifications (toasts, the bell, "your job
finished" in chat and downloads) every 20 s; comments, collections, the run chain and
an asset's pipeline runs every 15 s; asset cards and dashboards every 30 s; run lists,
run groups and connector queues on their own existing timers; admin themes every 2
minutes. A hidden tab does not poll.

Turning the switch on in an existing environment leaves the old stack behind (`cdk
deploy` never deletes a stack the app no longer creates): delete
`{prefix}-{env}-WebsocketTransportStack` once.

## What stays public

| Still public | Why |
|---|---|
| Cognito sign-in | The user pool has a domain, and AWS does not serve a user pool with a domain through PrivateLink. The browser and a few functions still need a path to Cognito |
| SAML and OIDC sign-in, the agents' machine token | They use the Cognito domain endpoints |
| Third-party APIs called by pipeline nodes and connectors | No endpoint serves them. NAT stays |
| The webhooks API | A separate public API. Turn it off with `webhooks.enabled: false` if that is not wanted |

## Known gaps

1. MCP client access is off (`mcp_access.enabled: false` is required): MCP clients reach
   `/mcp` and `/oauth/*` on the CloudFront domain, which this mode does not have.
2. The Cognito sign-in path is still public (see above). A user pool without a domain
   could use PrivateLink; that mode is not built.

## Deployed and measured

Deployed to a test account in us-east-1 and ca-central-1. Checked from a small instance
inside the VPC, reached through SSM, from a browser through an SSM port forward, and
from outside.

| Check | Result |
|---|---|
| The API's usual name from the internet | Does not resolve |
| The API's endpoint-specific name from the internet | Resolves to private addresses; the connection times out |
| The API's usual name inside the VPC | Resolves to the endpoint; an unauthenticated call is answered by the authorizer (401) |
| Deploy-time custom resources reach the private API | Yes. The face-index seed listed 1 tenant; hydration reconciled 20 of 20 entries |
| UI through the load balancer: `/`, a deep link, the same with a query, `aws-exports.json`, a script, a style sheet | 200, with the right content types. The deep links return the app's `index.html` |
| A request under any other name (the load balancer's bare address) | 404 |
| The UI bucket, anonymously, by its public S3 name | 403 |
| `/v1/*` through the load balancer, no token | 401 from the authorizer, the same answer as calling the API directly |
| A query string that looks like SQL injection | 403 from the web ACL |
| Port 80 | 301 to HTTPS |
| Response headers | HSTS, CSP, `X-Content-Type-Options`, `X-Frame-Options` present; no `Server` header from the load balancer |
| Sign-in, connectors, sync, search, image and video playback in a browser | Pass, both Regions |
| Image and video ingest (connector, trigger and pipeline functions in the VPC) | Pass, both Regions |
| A chat with a tool call through the site | Pass, both Regions |
| A connection quiet for 150 s, then reused | Pass, both Regions |
| The page with no WebSocket endpoint | 0 connection attempts; notifications read every 20 s; a toast 14 s after a new notification |

Found by deploying, and fixed:

1. A moved function that brings its own execution role failed to create (no
   `CreateNetworkInterface`). `grant_network_interface_access`.
2. The endpoint-specific API name made every service call fail with 401, because
   `caller_proof` binds a proof to the first label of the host. The API's usual name is
   aliased to the endpoint in a private hosted zone instead.
3. A custom resource that read network interface addresses failed with "Response object
   is too long". It returns only the addresses.
4. Response headers are listener attributes, not load balancer attributes.
5. A bucket named after the domain fell outside every wildcard S3 grant's exclusion list.
   The bucket keeps its platform name and the load balancer rewrites `Host`.
6. A `.internal` domain was refused by AgentCore Identity as an OAuth return URL.
   Refused at config time now.
7. `aws s3 sync --size-only` left KMS-encrypted objects in place when an environment
   moved from CloudFront; S3 refuses an unsigned request for those. The flag is dropped
   in private mode, so each build rewrites every file.
8. The rules answered on any `Host`, including the load balancer's bare address. Each
   rule now requires the site's name.
9. The load balancer's and AgentCore's service-linked roles are requested by `CoreStack`.
10. Two service callers were refused with 403 `INVALID_SIGNATURE` (see "The private API").
11. The gateway's VPC Lattice resource gateway took the VPC's default security group.

## Not verified

- A certificate from a real certificate authority. The test used a self-signed one.
- A name resolving to the load balancer through DNS. The tests pinned its address.
- A first deploy into an account that has never had Media Lake.
- A real workflow run and a real delegation in private mode (the two IAM runtimes were
  shown to reach and sign in to the private API, not to finish a run).

## How this was checked

Unit tests are in `infra/tests/stacks/test_private_access.py`,
`infra/tests/stacks/test_agents_private_access.py` and
`infra/tests/unit/config/test_private_access_config.py`; a deploy-time contract in
`infra/tests/test_deploy_time_contracts.py` holds for whichever mode the app was
synthesized in. The public synth is the same as before this feature.
