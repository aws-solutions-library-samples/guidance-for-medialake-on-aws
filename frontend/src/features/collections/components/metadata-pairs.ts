/**
 * Metadata pair⇄record conversion, separate from the editor component so fast
 * refresh keeps working — and so the conversion can be tested on its own, which
 * is where a key/value editor would lose or merge a field.
 */

export interface MetadataPair {
  /** Stable across edits so a row does not remount when its key changes. */
  rowId: string;
  key: string;
  value: string;
}

export function pairsFromRecord(record: Record<string, string> | undefined): MetadataPair[] {
  return Object.entries(record ?? {}).map(([key, value], index) => ({
    rowId: `${index}-${key}`,
    key,
    value: String(value ?? ''),
  }));
}

/** Blank keys dropped; duplicates resolve last-one-wins. */
export function recordFromPairs(pairs: MetadataPair[]): Record<string, string> {
  const out: Record<string, string> = {};
  for (const pair of pairs) {
    const key = pair.key.trim();
    if (!key) continue;
    out[key] = pair.value;
  }
  return out;
}
