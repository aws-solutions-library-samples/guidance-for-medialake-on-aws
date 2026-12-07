/** Client-side checks for an integration's node types and allowed hosts (see IntegrationAccessFields). */

const NODE_TYPE = /^[a-z0-9][a-z0-9-]{0,63}$/;
const HOST = /^(\*\.)?(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$/;
export const MAX_ACCESS_ENTRIES = 20;

/** `value` normalised for `kind`, or `null` when it is not a valid entry. */
export function normalizeAccessEntry(kind: 'nodeType' | 'host', value: string): string | null {
  const v = value.trim().toLowerCase().replace(/\.$/, '');
  if (kind === 'nodeType') return NODE_TYPE.test(v) ? v : null;
  if (!HOST.test(v) || /^\d+$/.test(v.split('.').pop() ?? '')) return null;
  return v;
}
