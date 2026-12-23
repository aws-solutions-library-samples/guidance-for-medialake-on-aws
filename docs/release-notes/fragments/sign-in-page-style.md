- **auth:** The hosted sign-in pages now use Cognito managed login with Media Lake's style. On an
  upgrade, deploy the MCP access stack straight after the auth stack (a full deploy does both):
  between the two, a new sign-in from an MCP client family (Claude, Claude Code) shows "Login
  pages unavailable". Sessions already signed in are not affected.
