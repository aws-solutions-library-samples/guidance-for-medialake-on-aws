/** The one short argument that tells steps apart in a list (a thread step, the Activity tab). */

const DETAIL_KEYS = ['query', 'q', 'text', 'prompt', 'name', 'title', 'asset_id', 'assetId', 'id'];
const DETAIL_MAX = 60;

/** One short argument that tells the steps apart in a list, or undefined. */
export function keyArgument(args: unknown): string | undefined {
  if (!args || typeof args !== 'object') return undefined;
  const record = args as Record<string, unknown>;
  const key =
    DETAIL_KEYS.find((k) => typeof record[k] === 'string' && (record[k] as string).trim()) ??
    Object.keys(record).find((k) => typeof record[k] === 'string' && (record[k] as string).trim());
  if (!key) return undefined;
  const value = (record[key] as string).trim().replace(/\s+/g, ' ');
  return value.length > DETAIL_MAX ? `${value.slice(0, DETAIL_MAX - 1)}…` : value;
}
