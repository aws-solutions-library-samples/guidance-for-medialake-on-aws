/**
 * Is MCP client access on for this deployment, and at which URL?
 *
 * The MCP endpoint and the plugin ZIP live on the UI's own origin, so the page needs no
 * config field: it probes the fixed, unauthenticated protected-resource document that the
 * OAuth front publishes (RFC 9728). 200 means the deployment has MCP access; anything else
 * (404 from S3 when `mcp_access.enabled` is false, a network error) means it does not.
 * Same approach as the basemap proxy: a constant route, probed, not routed through
 * aws-exports.json where a new field is easy to leave unrendered on long-lived stacks.
 */

import { useQuery } from '@tanstack/react-query';

export const MCP_PATH = '/mcp';
export const PLUGIN_ZIP_PATH = '/downloads/media-lake-claude-plugin.zip';
const PRM_PATH = '/.well-known/oauth-protected-resource/mcp';

export interface McpAccessInfo {
  enabled: boolean;
  /** Absolute URL of the MCP endpoint on this origin. */
  mcpUrl: string;
  /** Absolute URL of the Claude plugin ZIP on this origin. */
  pluginZipUrl: string;
}

export async function probeMcpAccess(
  origin: string = window.location.origin
): Promise<McpAccessInfo> {
  const info = {
    enabled: false,
    mcpUrl: `${origin}${MCP_PATH}`,
    pluginZipUrl: `${origin}${PLUGIN_ZIP_PATH}`,
  };
  try {
    const res = await fetch(`${origin}${PRM_PATH}`, { method: 'GET', cache: 'no-store' });
    if (!res.ok) return info;
    const body: unknown = await res.json();
    const resource =
      body &&
      typeof body === 'object' &&
      typeof (body as { resource?: unknown }).resource === 'string'
        ? (body as { resource: string }).resource
        : null;
    // Trust the document's own resource identifier when it is on this origin; otherwise
    // keep the origin-derived URL (the front always publishes the same-origin form).
    return {
      ...info,
      enabled: true,
      mcpUrl: resource && resource.startsWith(`${origin}/`) ? resource : info.mcpUrl,
    };
  } catch {
    return info;
  }
}

export function useMcpAccess() {
  return useQuery({
    queryKey: ['mcp-access', window.location.origin],
    queryFn: () => probeMcpAccess(),
    staleTime: 5 * 60 * 1000,
    retry: false,
  });
}
