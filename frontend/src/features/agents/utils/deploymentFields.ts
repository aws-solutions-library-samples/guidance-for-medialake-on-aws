/** Field parsing for the deployment dialog and agent details. */

/** A whole number from 0 to 100, or null. */
export function parseWeight(raw: string): number | null {
  if (!/^\d{1,3}$/.test(raw.trim())) return null;
  const n = Number(raw.trim());
  return n >= 0 && n <= 100 ? n : null;
}

/** Comma- or space-separated tenant ids, de-duplicated. */
export function parseTenants(raw: string): string[] {
  return Array.from(new Set(raw.split(/[\s,]+/).filter(Boolean)));
}

/** Capability names, lowercased and de-duplicated. */
export function parseCapabilities(raw: string): string[] {
  return Array.from(
    new Set(
      raw
        .split(/[\s,]+/)
        .map((c) => c.trim().toLowerCase())
        .filter(Boolean)
    )
  );
}
