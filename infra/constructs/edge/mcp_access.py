"""CloudFront behaviors that put MCP client access on the UI's own domain.

Three path groups on the existing distribution:

* ``/mcp`` → the AgentCore Gateway. All methods, nothing cached, every viewer header except
  ``Host`` forwarded (``Authorization``, ``Mcp-Session-Id``, ``Mcp-Protocol-Version``). A
  **viewer-request** CloudFront Function answers a request with no, malformed or expired
  bearer token with the ``401`` MCP clients need: an absolute ``resource_metadata`` pointer
  at this host's protected-resource document. A viewer-response function cannot do that
  job (CloudFront does not run them when the origin answers ``>= 400``), and the Gateway's
  own ``401`` points at the Gateway's PRM, whose ``resource`` is the Gateway URL, which the
  client would reject.
* ``/oauth/*`` and ``/.well-known/oauth-*`` → the OAuth front's REST API (McpAccessStack),
  with the stage as the origin path and the ``X-Origin-Verify`` secret CloudFront already
  sends the main API.

The WAF rate rule is exempted for these paths from the vendors' egress ranges in
``EdgeStack`` (``mcp_access.vendor_cidrs``), not here: the CLOUDFRONT-scope ACL lives in
us-east-1 with EdgeStack.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, Stack
from aws_cdk import aws_cloudfront as cloudfront
from aws_cdk import aws_cloudfront_origins as origins
from aws_cdk import aws_secretsmanager as secretsmanager

from constructs import Construct

#: Managed policies: CachingDisabled, AllViewerExceptHostHeader.
_CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
_ALL_VIEWER_EXCEPT_HOST = "b689b0a8-53d0-40ab-baf2-68738e2966ac"

#: The paths the OAuth front serves. ``/.well-known/oauth-protected-resource/mcp`` is
#: covered by the ``/.well-known/oauth-*`` pattern.
FRONT_PATH_PATTERNS = ("/oauth/*", "/.well-known/oauth-*")
MCP_PATH = "/mcp"

MCP_401_FUNCTION_CODE = r"""
function handler(event) {
  var req = event.request;
  var auth = req.headers['authorization'];
  var token = auth ? auth.value : '';
  if (token.slice(0, 7).toLowerCase() === 'bearer ') {
    token = token.slice(7);
    var parts = token.split('.');
    if (parts.length === 3) {
      try {
        var payload = JSON.parse(Buffer.from(parts[1], 'base64url').toString('utf8'));
        if (!payload.exp || payload.exp * 1000 > Date.now() - 30000) {
          return req;  // well-formed and not expired: the Gateway validates it for real
        }
      } catch (e) {}
    }
  }
  var host = req.headers.host.value;
  return {
    statusCode: 401,
    statusDescription: 'Unauthorized',
    headers: {
      'www-authenticate': { value: 'Bearer resource_metadata="https://' + host + '/.well-known/oauth-protected-resource/mcp"' },
      'content-type': { value: 'application/json' },
      'cache-control': { value: 'no-store' }
    },
    body: { encoding: 'text', data: '{"jsonrpc":"2.0","id":null,"error":{"code":-32001,"message":"Authentication required"}}' }
  };
}
"""


@dataclass
class McpAccessBehaviorsProps:
    environment: str
    resource_prefix: str
    #: ``https://<gateway-id>.gateway.bedrock-agentcore.<region>.amazonaws.com/mcp``
    gateway_mcp_url: str
    #: ``<api-id>.execute-api.<region>.amazonaws.com``
    front_api_domain: str
    front_api_stage: str
    x_origin_verify_secret: secretsmanager.ISecret


class McpAccessBehaviors(Construct):
    """Builds the behaviors; ``UserInterfaceStack`` merges them into the distribution."""

    def __init__(self, scope: Construct, construct_id: str, props: McpAccessBehaviorsProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)

        cache_disabled = cloudfront.CachePolicy.from_cache_policy_id(
            self, "CachingDisabled", _CACHING_DISABLED
        )
        all_viewer = cloudfront.OriginRequestPolicy.from_origin_request_policy_id(
            self, "AllViewerExceptHost", _ALL_VIEWER_EXCEPT_HOST
        )

        # --- /mcp -> Gateway ---------------------------------------------------
        from aws_cdk import Fn, Token

        if Token.is_unresolved(props.gateway_mcp_url):
            gateway_host = Fn.select(2, Fn.split("/", props.gateway_mcp_url))
        else:
            from urllib.parse import urlparse

            gateway_host = urlparse(props.gateway_mcp_url).netloc
        gateway_origin = origins.HttpOrigin(
            gateway_host,
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
            # Tool calls can be slow (model-backed routes); streams stay open longer.
            read_timeout=Duration.seconds(60),
            keepalive_timeout=Duration.seconds(5),
        )
        self._mcp_401 = cloudfront.Function(
            self,
            "Mcp401Function",
            function_name=f"{props.resource_prefix}-{props.environment}-mcp-401",
            runtime=cloudfront.FunctionRuntime.JS_2_0,
            comment="Answer unauthenticated /mcp with a 401 that names this host's OAuth protected-resource metadata",
            code=cloudfront.FunctionCode.from_inline(MCP_401_FUNCTION_CODE),
        )
        mcp_behavior = cloudfront.BehaviorOptions(
            origin=gateway_origin,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
            cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD,
            cache_policy=cache_disabled,
            origin_request_policy=all_viewer,
            compress=False,
            function_associations=[
                cloudfront.FunctionAssociation(
                    function=self._mcp_401, event_type=cloudfront.FunctionEventType.VIEWER_REQUEST
                )
            ],
        )

        # --- /oauth/*, /.well-known/oauth-* -> OAuth front -------------------------------
        secret_ref = f"{{{{resolve:secretsmanager:{props.x_origin_verify_secret.secret_arn}:SecretString:headerValue}}}}"
        front_origin = origins.HttpOrigin(
            props.front_api_domain,
            origin_path=f"/{props.front_api_stage}",
            protocol_policy=cloudfront.OriginProtocolPolicy.HTTPS_ONLY,
            custom_headers={"X-Origin-Verify": secret_ref},
            read_timeout=Duration.seconds(30),
        )
        front_behavior = cloudfront.BehaviorOptions(
            origin=front_origin,
            viewer_protocol_policy=cloudfront.ViewerProtocolPolicy.HTTPS_ONLY,
            allowed_methods=cloudfront.AllowedMethods.ALLOW_ALL,
            cached_methods=cloudfront.CachedMethods.CACHE_GET_HEAD,
            cache_policy=cache_disabled,
            origin_request_policy=all_viewer,
            compress=False,
        )

        self._behaviors: dict[str, cloudfront.BehaviorOptions] = {MCP_PATH: mcp_behavior}
        for pattern in FRONT_PATH_PATTERNS:
            self._behaviors[pattern] = front_behavior
        _ = stack  # kept for symmetry with sibling constructs that name resources by stack

    @property
    def behaviors(self) -> dict[str, cloudfront.BehaviorOptions]:
        return dict(self._behaviors)
