/**
 * How big a member's permissions are in the token, measured the way the token is built.
 *
 * The server collapses a scope set with `normalize_scopes` and joins it with commas
 * (`pre_token_gen/handler.py`, `_encode_scopes`); past 2,048 bytes the end of the sorted list is
 * dropped without an error. This is a port of that function over `scopeGranted`, the port of
 * `permission_granted`. `layers/shared-utilities/tests/fixtures/normalize_scopes_cases.json` holds
 * both to the same answers.
 */
import { scopeGranted } from '@/authorization/utils/spaceAccess';

export const CLAIM_LIMIT_BYTES = 2048;
/** Warn when fewer than this many bytes are left. About four more Spaces with short ids. */
export const NEAR_LIMIT_MARGIN_BYTES = 100;

export function normalizeScopes(scopes: Iterable<string>): string[] {
  const uniq = [...new Set([...scopes].filter((s) => s && s.includes(':')))].sort();
  return uniq.filter(
    (scope) =>
      !scopeGranted(
        uniq.filter((s) => s !== scope),
        scope
      )
  );
}

/** Bytes of the `custom:permissions` claim for these scopes. */
export function claimBytes(scopes: Iterable<string>): number {
  return new TextEncoder().encode(normalizeScopes(scopes).join(',')).length;
}

export type SizeState = 'ok' | 'near' | 'over';

export function sizeState(bytes: number): SizeState {
  if (bytes > CLAIM_LIMIT_BYTES) return 'over';
  return bytes >= CLAIM_LIMIT_BYTES - NEAR_LIMIT_MARGIN_BYTES ? 'near' : 'ok';
}
