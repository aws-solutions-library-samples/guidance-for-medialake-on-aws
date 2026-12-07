/**
 * Turn a webhooks API refusal into something a person can act on.
 *
 * The management API answers with a stable upper-case code (`MAPPING_INVALID`,
 * `URL_SECRET_NOT_ALLOWED`, …) and a precise but technical message
 * (`'issue.[key': Invalid jmespath expression: Incomplete expression…`). The toast
 * leads with a plain sentence for the code and keeps the server's detail after it,
 * so the user both understands what to change and can see exactly where.
 */

/** The `t` from `useI18n`: a plain string-keyed translator. */
type Translate = (key: string, options?: Record<string, unknown>) => string;

/** Codes the webhooks management API returns that have their own wording. */
const KNOWN_CODES = new Set([
  'MAPPING_INVALID',
  'MAPPING_FAILED',
  'URL_SECRET_NOT_ALLOWED',
  'VERIFIER_NOT_ALLOWED',
  'SIGNATURE_REQUIRED',
  'VERIFIER_CONFIG_INVALID',
  'SECRET_UNRESOLVED',
  'SECRET_REF_EXISTS',
  'SECRET_REF_DUPLICATE',
  'SECRET_LIMIT',
  'SECRET_TOO_SHORT',
  'SECRET_NOT_FOUND',
  'GRACE_INVALID',
  'ENDPOINT_LIMIT',
  'ENDPOINT_NOT_ACTIVE',
  'DELIVERY_NOT_FOUND',
  'WEBHOOKS_DISABLED',
  'TARGET_INVALID',
  'CIDR_INVALID',
  'NOT_FOUND',
  'FORBIDDEN',
]);

export function describeWebhookError(error: unknown, t: Translate, fallbackKey: string): string {
  const code = (error as { code?: unknown } | null)?.code;
  const detail = error instanceof Error ? error.message : '';
  if (typeof code === 'string' && KNOWN_CODES.has(code)) {
    const friendly = t(`WEBHOOKS.ERRORS.CODES.${code}`);
    // Keep the server's specifics (which expression, which verifier) after the
    // sentence; drop them when they merely repeat the code.
    return detail && detail.toUpperCase() !== code ? `${friendly} ${detail}` : friendly;
  }
  return detail || t(fallbackKey);
}
