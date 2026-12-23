# Custom Authorizer for API Gateway

Multi-strategy authentication and authorization Lambda function for API Gateway with support for JWT (Cognito), IAM (service-to-service), and API Keys.

## Overview

This custom authorizer implements a unified security layer for Media Lake APIs with:

- **Multi-Strategy Authentication**: JWT, IAM Signature V4, and API Keys
- **Amazon Verified Permissions (AVP)**: Fine-grained attribute-based access control
- **Multi-Layer Caching**: In-memory (L1) and DynamoDB (L4) caching
- **Comprehensive Audit Logging**: All authentication and authorization events
- **High Performance**: < 30ms with cache hits, < 100ms without

## Architecture

```
API Gateway Request
        ↓
[Custom Authorizer Lambda]
        ↓
[Strategy Detection] → JWT / IAM / API Key
        ↓
[Authentication]
        ↓
[Principal Builder]
        ↓
[AVP Authorization] ← [Multi-Layer Cache]
        ↓
[IAM Policy Generator]
        ↓
[Audit Logging]
        ↓
API Gateway Response (Allow/Deny + Context)
```

## Supported Authentication Strategies

### 1. JWT (Cognito User Pools)

**Use Case**: User-facing APIs

**Headers**:

```http
Authorization: Bearer {jwt_token}
```

**Rate Limit**: 100 requests/minute

**Claims Extracted** (from the **access** token — the authorizer only validates `token_use == "access"`):

- `sub`: User ID
- `custom:tenant_id`: Tenant identifier (required; a token missing it is rejected fail-closed)
- `custom:permissions`: Comma-separated `resource:action` scopes (→ `Principal.permissions`)
- `custom:teams`: Comma-separated team memberships (→ `Principal.teams`; parsed in `strategies/jwt_strategy.py`)

> `custom:teams` is derived into parent `MediaLake::Group` entities for AVP, so a Cedar team policy can match on it. Cognito groups (`cognito:groups`) are not used: they are pool-wide names shared by every tenant and are never an authorization input.

**Features**:

- JWKS caching with 1-hour TTL
- Signature verification using Cognito public keys
- Token expiration validation
- Token type validation (access tokens only)

### 2. IAM (AWS Signature V4)

**Use Case**: Service-to-service communication

**Headers**:

```http
Authorization: AWS4-HMAC-SHA256 Credential=...
X-Tenant-ID: {tenant_id}  # Required; a missing or reserved tenant id is refused
```

**Rate Limit**: 1000 requests/minute

**Features**:

- AWS Signature V4 validation by API Gateway
- Service identity lookup from DynamoDB
- Extract service principal from IAM role ARN
- Higher rate limits for internal services

### 3. API Key

**Use Case**: External integrations

**Headers**:

```http
Authorization: ApiKey ml_live_abc123xyz...
```

**Rate Limit**: Configurable per key

**Features**:

- HMAC-SHA256 key storage with a Secrets Manager-held platform key
- Creator authority is a hard ceiling: issuance and rotation cannot delegate capabilities the actor does not hold
- Indexed-hash lookup via the `HashIndex` GSI (`GSI1PK = HASH#{keyHash}`) — **no table scans**
- IP allowlist enforcement (fail-closed)
- Scoped permissions (actions + resources)
- Automatic expiration handling — fail-closed: an absent/unparseable `expiresAt` denies
- Rotation with a grace window — a rotated key is denied on the read path once its `grace_expires_at` elapses
- Tenant switch — when a tenant turns the setting `api_keys_enabled` off, its keys are refused (`tenant_setting_gates.py`, read from the `settings` map of the tenant's config row through `tenant_settings.py`). Creating and rotating a key is refused too (`ROUTE_TENANT_SETTING_GATES` in `route_permissions.py`, checked after the permission check). An unreadable setting refuses. A switch-off is seen within about a minute (60-second per-tenant cache; the API Gateway result cache is off)

> **Read-only authorizer.** The authorizer has **read** access to the API-keys table only. Usage-stat tracking (`lastUsedAt`/`usageCount`) was intentionally removed from the authorizer (least privilege); all writes — create/revoke/rotate — belong to the API-key management API (`backend/src/auth/api/`).

## Environment Variables

### Required

| Variable               | Description                                 | Example             |
| ---------------------- | ------------------------------------------- | ------------------- |
| `COGNITO_USER_POOL_ID` | Cognito User Pool ID for JWT validation     | `us-east-1_ABC123`  |
| `COGNITO_REGION`       | AWS region for Cognito                      | `us-east-1`         |
| `AVP_POLICY_STORE_ID`  | Amazon Verified Permissions policy store ID | `ABC123XYZ`         |
| `AUTH_TABLE_NAME`      | DynamoDB table for auth data                | `MediaLake-Auth`    |
| `API_KEYS_TABLE_NAME`  | DynamoDB table for API keys                 | `MediaLake-ApiKeys` |

### Optional

| Variable                   | Description                     | Default     |
| -------------------------- | ------------------------------- | ----------- |
| `ENABLE_AVP_AUTHORIZATION` | Enable AVP authorization checks | `false`     |
| `AWS_REGION`               | AWS region                      | `us-east-1` |

## DynamoDB Schema

### Auth Table

**Service Identity**:

```json
{
  "PK": "SERVICE#{serviceId}",
  "SK": "IDENTITY",
  "serviceId": "groups-service",
  "roleArn": "arn:aws:iam::123456789012:role/MediaLake-GroupsService",
  "allowedActions": ["users:read", "permissions:read"],
  "rateLimit": {
    "requestsPerMinute": 1000,
    "burstLimit": 100
  }
}
```

**Authorization Cache**:

```json
{
  "PK": "CACHE#auth:v2:{tenantId}:{principalType}:{principalId}:{action}:{resourceType}:{resourceId}",
  "SK": "DECISION",
  "decision": "Allow",
  "reasons": ["Policy editor-policy determined ALLOW"],
  "policyIds": ["policy-editor"],
  "createdAt": "2025-01-15T10:30:00Z",
  "ttl": 1705068100
}
```

### API Keys Table

```json
{
  "PK": "TENANT#tenant-123#APIKEY#ak-uuid",
  "SK": "METADATA",
  "keyId": "ak-uuid",
  "keyHash": "sha256:...",
  "keyPrefix": "ml_live_abc",
  "tenantId": "tenant-123",
  "name": "CI/CD Pipeline Key",
  "status": "active",
  "expiresAt": "2025-01-01T00:00:00Z",
  "rateLimit": {
    "requestsPerMinute": 100,
    "burstLimit": 20
  },
  "allowedIPs": ["10.0.0.0/8"],
  "allowedActions": ["assets:create", "assets:read"],
  "allowedResources": ["assets/*"],
  "createdBy": "admin-user-id",
  "createdAt": "2024-01-01T00:00:00Z",
  "lastUsedAt": "2024-01-15T12:30:00Z",
  "usageCount": 1523
}
```

## API Gateway Integration

### Authorizer Configuration

```yaml
Type: REQUEST # dispatches disjoint Bearer, SigV4, and ApiKey Authorization schemes
AuthorizerUri: !Sub arn:aws:apigateway:${AWS::Region}:lambda:path/2015-03-31/functions/${AuthorizerFunction.Arn}/invocations
AuthorizerResultTtlInSeconds: 0 # mandatory: rate/IP/revocation checks run every request
IdentitySource: method.request.header.Authorization,context.httpMethod,context.path
# x-api-key is intentionally unsupported; API keys use Authorization: ApiKey <key>.
```

### Response Format

The authorizer returns an IAM policy with context:

```json
{
  "principalId": "user-123",
  "policyDocument": {
    "Version": "2012-10-17",
    "Statement": [
      {
        "Action": "execute-api:Invoke",
        "Effect": "Allow",
        "Resource": "arn:aws:execute-api:us-east-1:123456789012:api123/prod/*/*"
      }
    ]
  },
  "context": {
    "userId": "user-123",
    "tenantId": "tenant-456",
    "email": "user@example.com",
    "teams": "editors,reviewers",
    "permissions": "assets:read,assets:write",
    "principalType": "user",
    "authStrategy": "jwt",
    "correlationId": "550e8400-e29b-41d4-a716-446655440000"
  }
}
```

### Accessing Context in Lambda

Downstream Lambda functions can access the authorizer context:

```python
def handler(event, context):
    # Access authorizer context
    request_context = event["requestContext"]
    authorizer = request_context.get("authorizer", {})

    user_id = authorizer.get("userId")
    tenant_id = authorizer.get("tenantId")
    teams = authorizer.get("teams", "").split(",")
    principal_type = authorizer.get("principalType")

    # Use context for tenant isolation, logging, etc.
```

## Caching Strategy

### Multi-Layer Cache

| Layer | Storage       | TTL    | Scope         | Hit Latency |
| ----- | ------------- | ------ | ------------- | ----------- |
| L1    | Lambda Memory | 5 min  | Per container | < 1ms       |
| L4    | DynamoDB      | 1 hour | Persistent    | < 20ms      |

### Cache Key Format

```
auth:v2:{tenantId}:{principalType}:{principalId}:{action}:{resourceType}:{resourceId}
```

### Cache Invalidation

Cache is automatically invalidated on:

- User group membership changes
- Permission updates
- Policy changes in AVP
- API key revocation

## Authorization Flow

Authorization is **fail-closed and two-tier**. After authentication the
working decision defaults to **DENY** (`handler.py`); an affirmative permit is
granted only where one is proven.

**Tier 1 — coarse edge RBAC (always on).** `route_permissions.get_required_permission(method, path)`
returns one of three kinds, and the handler treats them fail-closed:

- `"NOT_FOUND"` → **DENY** (`ForbiddenError`) — the route is not in the table; no implicit allow.
- `None` → **ALLOW** — a *sanctioned* permission-less route (self-service `/me`, `health`,
  onboarding reads, internal IAM-SigV4 routes). This is the one place a non-capability permit is
  granted; the set is locked by `tests/guardrails/test_permissionless_routes_allowlist.py`.
- a capability string (e.g. `assets:read`) → RBAC check via `permissions.permission_granted`
  (the single matcher, which encodes the **platform carve-out**); pass → ALLOW, miss → `ForbiddenError`.

**Tier 2 — fine-grained ABAC via AVP/Cedar (when `ENABLE_AVP_AUTHORIZATION` is on; the deployed
CDK forces it on).** For a capability route that passed Tier 1:

1. Resolve resource attributes at decision time — real `owner` + true `tenant_id` — bounded by a
   botocore timeout and a vendored circuit breaker; **fail-closed (DENY) on timeout / breaker-open /
   not-found / missing attribute** (`resource_attributes.py` + `resilience.py`).
2. **Check cache**: cached decision (L1 → L4); the cache key includes an attribute fingerprint so a
   changed owner/tenant does not serve a stale ALLOW.
3. **Call AVP** `IsAuthorized` if not cached; cache the decision (errored decisions are **not** cached).
4. **Generate policy**: Allow/Deny IAM policy.
5. **Audit log**: emit permit/deny + reason.

Composition is `Tier-1-RBAC-pass ∧ Tier-2-Cedar-ALLOW = PERMIT`; the tenant-mismatch Cedar `forbid`
is non-overridable. With AVP **off**, Tier 1 is the sole enforcement point — it is fail-closed, not
allow-all.

## Error Handling

### Authentication Errors (401 Unauthorized)

- `INVALID_TOKEN`: JWT token invalid or expired
- `INVALID_API_KEY`: API key invalid, expired, or revoked
- `INVALID_SIGNATURE`: AWS Signature V4 validation failed
- `MISSING_AUTH`: No authentication credentials provided

### Authorization Errors (403 Forbidden)

- `FORBIDDEN`: Insufficient permissions (AVP denied)
- `TENANT_MISMATCH`: Resource belongs to different tenant
- `IP_NOT_ALLOWED`: Source IP not in API key allowlist

### Rate Limiting (429 Too Many Requests)

- `RATE_LIMITED`: Rate limit exceeded for principal

## Testing

### Run Unit Tests

```bash
# from the repository root
./scripts/ci/backend-domain-tests.sh auth
```

### Test JWT Strategy

```python
import pytest
from strategies.jwt_strategy import JWTStrategy


@pytest.mark.asyncio
async def test_jwt_authentication():
    strategy = JWTStrategy()
    headers = {"authorization": "Bearer valid.jwt.token"}
    principal = await strategy.authenticate(headers)
    assert principal.principalType == PrincipalType.USER
```

### Manual Testing

**Test JWT Authentication**:

```bash
# Get a valid Cognito token
TOKEN=$(aws cognito-idp initiate-auth ...)

# Test authorizer
curl -H "Authorization: Bearer $TOKEN" \
  https://api.medialake.example.com/v1/assets
```

**Test API Key Authentication**:

```bash
curl -H "Authorization: ApiKey ml_live_abc123xyz..." \
  https://api.medialake.example.com/v1/assets
```

## Deployment

### Using CDK

```python
from aws_cdk import (
    aws_lambda as lambda_,
    aws_apigateway as apigw,
    Duration,
)

# Create authorizer function (entry = handler.handler)
authorizer_fn = lambda_.Function(
    self,
    "CustomAuthorizer",
    runtime=lambda_.Runtime.PYTHON_3_11,
    handler="handler.handler",
    code=lambda_.Code.from_asset("backend/src/auth/custom_authorizer"),
    timeout=Duration.seconds(10),
    memory_size=512,
    environment={
        "COGNITO_USER_POOL_ID": user_pool.user_pool_id,
        "COGNITO_REGION": self.region,
        "AVP_POLICY_STORE_ID": policy_store.policy_store_id,
        "AUTH_TABLE_NAME": auth_table.table_name,
        "API_KEYS_TABLE_NAME": api_keys_table.table_name,
        "ENABLE_AVP_AUTHORIZATION": "true",
    },
)

# Grant permissions — the authorizer is READ-ONLY on the api-keys table (least privilege).
auth_table.grant_read_write_data(authorizer_fn)
api_keys_table.grant_read_data(authorizer_fn)
policy_store.grant_is_authorized(authorizer_fn)

# Create API Gateway authorizer
authorizer = apigw.RequestAuthorizer(
    self,
    "Authorizer",
    handler=authorizer_fn,
    identity_sources=[
        apigw.IdentitySource.header("Authorization"),
        apigw.IdentitySource.context("httpMethod"),
        apigw.IdentitySource.context("path"),
    ],
    # Caching must stay off: a cached policy would skip revocation, IP and scope checks.
    results_cache_ttl=Duration.seconds(0),
)

# Attach to API
api.root.add_method(
    "GET",
    integration,
    authorizer=authorizer,
    authorization_type=apigw.AuthorizationType.CUSTOM,
)
```

## Performance Optimization

### Best Practices

1. **Keep result caching off**: `AuthorizerResultTtlInSeconds` must be 0, so revocation, IP allow-lists and resource scopes are checked on every request
2. **Provision Lambda**: Use provisioned concurrency for consistent performance
3. **Monitor Cold Starts**: Track cold start metrics in CloudWatch
4. **Optimize Memory**: 512 MB is recommended for JWT validation
5. **Use VPC Endpoints**: For DynamoDB and Secrets Manager access

### Performance Targets

| Metric               | Target  | Notes               |
| -------------------- | ------- | ------------------- |
| JWT Validation       | < 10ms  | With JWKS cache hit |
| API Key Lookup       | < 20ms  | DynamoDB query      |
| AVP Check (cached)   | < 5ms   | L1 cache hit        |
| AVP Check (uncached) | < 50ms  | API call to AVP     |
| Total (cache hit)    | < 30ms  | End-to-end          |
| Total (cache miss)   | < 100ms | End-to-end          |

## Monitoring

### CloudWatch Metrics

```python
from aws_lambda_powertools import Metrics

metrics = Metrics(namespace="MediaLake/Authorizer")

# Track authentication strategy usage
metrics.add_metric(name="AuthStrategy", unit="Count", value=1)
metrics.add_dimension(name="Strategy", value=strategy_type)

# Track cache hit rate
metrics.add_metric(name="CacheHit", unit="Count", value=1)
metrics.add_dimension(name="Layer", value="L1")

# Track authorization decisions
metrics.add_metric(name="AuthDecision", unit="Count", value=1)
metrics.add_dimension(name="Decision", value="Allow")
```

### CloudWatch Logs Insights Queries

**Authentication failures**:

```
fields @timestamp, principal.id, error.code, error.message
| filter eventType = "AUTHENTICATION_FAILURE"
| sort @timestamp desc
| limit 100
```

**Authorization denials**:

```
fields @timestamp, principal.id, action, decision, reasons
| filter decision = "Deny"
| sort @timestamp desc
| limit 100
```

### Alarms

```python
# High authentication failure rate
alarm = cloudwatch.Alarm(
    self,
    "AuthFailureAlarm",
    metric=authorizer_fn.metric_errors(),
    threshold=10,
    evaluation_periods=2,
    alarm_description="High authentication failure rate",
)
```

## Security Considerations

### Token Security

- **JWT**: RS256 algorithm, 1-hour TTL, rotated refresh tokens
- **API Keys**: HMAC-SHA256 hashed (keyed by a Secrets Manager secret), never logged in plain text
- **IAM**: Signature V4 validation by API Gateway

### Data Protection

- All sensitive data encrypted at rest (KMS)
- TLS 1.2+ for all communications
- PII masked in logs
- API keys never returned after creation

### Best Practices

1. **Rotate API Keys**: Implement regular rotation with grace periods
2. **Monitor Suspicious Activity**: Alert on anomalous patterns
3. **Principle of Least Privilege**: Grant minimum required permissions
4. **Regular Audits**: Review access logs and authorization decisions
5. **Tenant Isolation**: Always validate tenant_id matches resource

## Troubleshooting

### Common Issues

**Issue**: `INVALID_TOKEN: Token has expired`

- **Solution**: Client needs to refresh token using refresh token flow

**Issue**: `INVALID_API_KEY: API key not found`

- **Solution**: Verify key is correctly stored in DynamoDB with proper hash

**Issue**: `AVP_ERROR: Authorization service error`

- **Solution**: Check AVP policy store is accessible and policies are valid

**Issue**: High latency (> 100ms)

- **Solution**: Check JWKS cache, DynamoDB cache, and AVP response times

### Debug Mode

Enable debug logging:

```python
import os

os.environ["LOG_LEVEL"] = "DEBUG"
```

View detailed logs in CloudWatch:

```bash
aws logs tail /aws/lambda/CustomAuthorizer --follow
```

## References

- [API Gateway Custom Authorizers](https://docs.aws.amazon.com/apigateway/latest/developerguide/apigateway-use-lambda-authorizer.html)
- [Amazon Verified Permissions](https://docs.aws.amazon.com/verifiedpermissions/latest/userguide/what-is-avp.html)
- [AWS Lambda Powertools Python](https://awslabs.github.io/aws-lambda-powertools-python/)
- [Cognito User Pools](https://docs.aws.amazon.com/cognito/latest/developerguide/cognito-user-identity-pools.html)

## License

See [LICENSE.txt](../../../../LICENSE.txt)
