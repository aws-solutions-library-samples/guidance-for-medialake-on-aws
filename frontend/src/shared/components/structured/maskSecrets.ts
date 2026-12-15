/**
 * maskSecrets — replace the value of every secret-looking key before a payload
 * reaches the DOM.
 *
 * Defence in depth, not the primary control: the backend writes secrets as
 * `secret://NAME` references and redacts recorded calls when it stores them. A
 * node that puts a credential somewhere that middleware did not see must still
 * never be rendered, so every view that shows a recorded payload masks it again
 * here on the way out.
 *
 * Lives in the shared layer because every structured view needs it; it used to
 * sit inside a pipelines component file and be imported from there by two model
 * files, which made a security helper depend on a UI component.
 */

const SECRET_RE =
  /(secret|password|passwd|token|credential|api_?key|access_?key|private_?key|authorization)/i;

/** The placeholder a masked value is replaced with. */
export const MASKED_VALUE = '***';

/** True when a key's NAME says its value is a credential. */
export function isSecretKey(key: string): boolean {
  return SECRET_RE.test(key);
}

/** Recursively mask secret-looking keys in a payload. Never mutates the input. */
export function maskSecrets(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(maskSecrets);
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
      out[key] = isSecretKey(key) ? MASKED_VALUE : maskSecrets(child);
    }
    return out;
  }
  return value;
}
