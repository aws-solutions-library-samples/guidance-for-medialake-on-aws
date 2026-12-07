"""OAuth front for MCP clients — an interim protocol adapter in front of Cognito.

MCP clients (Claude Desktop, Claude Code, Amazon Quick) discover an OAuth authorization
server from the MCP endpoint and expect RFC 8414 metadata with PKCE advertised, client
registration without an admin (CIMD or DCR), loopback redirects on any port, and RFC 9207
``iss`` on authorization responses. Cognito offers none of those today. This package adds
exactly those pieces and relays the sign-in to Cognito; it never issues, signs or stores a
token, and it does not authorize tool calls (the Gateway's JWT check and the API authorizer
do).

Layering follows the other domains: ``domain/`` is pure (no AWS), ``infra/`` holds the KMS,
Cognito and CIMD adapters, ``api/`` is the Lambda handler. Retire the package once Cognito
natively supports RFC 8414 metadata with PKCE, CIMD or DCR, loopback redirects on any port,
and RFC 9207 ``iss``.

"""
