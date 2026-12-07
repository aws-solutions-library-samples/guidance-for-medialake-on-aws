/**
 * Enterprise Federation IdP Property Tests
 *
 * Two layers of the sign-in-surface contract:
 *
 * 1. Config parsing (`parseFederatedIdps`): the enabled-IdP list read from
 *    `aws-exports.json` (deployed) or `VITE_COGNITO_FEDERATED_IDPS` (local) is
 *    sanitized to well-formed `{name, label}` entries; malformed input yields an
 *    empty list so the login page always falls back to the single Cognito button
 *    (no regression).
 *
 * 2. Per-IdP forwarding (`CognitoAuthProvider.getOAuthSignInUrl`): each configured
 *    IdP button calls `signInWithOAuth('<idpName>')`, and the provider forwards that
 *    name verbatim as `identity_provider=<idpName>` in the Hosted UI authorize URL,
 *    so the browser is routed to the correct enterprise IdP. Empty list → the app
 *    only ever asks for `'COGNITO'` (proven in hostedUiRedirect.property.test.tsx).
 *
 * **Validates: offer each configured IdP; route to Hosted UI with
 * the correct identity_provider**
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';
import { parseFederatedIdps } from '@/config/awsConfig';

// A Cognito provider name: alphanumeric + hyphen, 3-50 chars (Task 2 idp_id rules).
const idpNameArb = fc
  .array(
    fc.constantFrom(...'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-'.split('')),
    { minLength: 3, maxLength: 50 }
  )
  .map((chars) => chars.join(''))
  .filter((s) => s.length >= 3);

// A display label as an operator would configure it: non-blank and already
// trimmed. The parser trims labels and falls back to the name for a blank one,
// so an arbitrary that produced " " or " x" asserted the wrong thing (and failed
// only on some seeds). Those cases are pinned by the explicit test below.
const idpArb = fc.record({
  name: idpNameArb,
  label: fc
    .string({ minLength: 1, maxLength: 40 })
    .filter((s) => s.trim().length > 0 && s.trim() === s),
});

describe('parseFederatedIdps (config contract)', () => {
  it('normalizes well-formed {name,label} entries from an array', () => {
    fc.assert(
      fc.property(fc.array(idpArb, { minLength: 1, maxLength: 6 }), (idps) => {
        const parsed = parseFederatedIdps(idps);
        expect(parsed).toHaveLength(idps.length);
        parsed.forEach((p, i) => {
          expect(p.name).toBe(idps[i].name.trim());
          expect(p.label).toBe(idps[i].label.trim() || idps[i].name.trim());
        });
      }),
      { numRuns: 100 }
    );
  });

  it('parses the same entries from a JSON string (the SSM/env-var shape)', () => {
    fc.assert(
      fc.property(fc.array(idpArb, { minLength: 1, maxLength: 6 }), (idps) => {
        const parsed = parseFederatedIdps(JSON.stringify(idps));
        expect(parsed.map((p) => p.name)).toEqual(idps.map((i) => i.name));
      }),
      { numRuns: 100 }
    );
  });

  it('trims a label and falls back to the name for a blank one', () => {
    const parsed = parseFederatedIdps([
      { name: 'okta-corp', label: '  Okta  ' },
      { name: 'azure-ad', label: '   ' },
    ]);
    expect(parsed).toEqual([
      { name: 'okta-corp', label: 'Okta' },
      { name: 'azure-ad', label: 'azure-ad' },
    ]);
  });

  it('falls back to name when label is missing', () => {
    const parsed = parseFederatedIdps([{ name: 'okta-corp' }]);
    expect(parsed).toEqual([{ name: 'okta-corp', label: 'okta-corp' }]);
  });

  it('drops malformed entries (no name) without throwing', () => {
    const parsed = parseFederatedIdps([
      { name: 'good', label: 'Good' },
      { label: 'no-name' },
      42,
      null,
      'string',
    ]);
    expect(parsed).toEqual([{ name: 'good', label: 'Good' }]);
  });

  it('returns an empty list for any non-array / invalid JSON (fail-safe to Cognito button)', () => {
    fc.assert(
      fc.property(
        fc.oneof(
          fc.constant('not json {['),
          fc.constant('{}'),
          fc.constant('"a string"'),
          fc.constant('42'),
          fc.constant(''),
          fc.integer().map(String)
        ),
        (raw) => {
          expect(parseFederatedIdps(raw)).toEqual([]);
        }
      ),
      { numRuns: 100 }
    );
  });

  it('an empty configured list yields no IdP buttons (single Cognito button, no regression)', () => {
    expect(parseFederatedIdps([])).toEqual([]);
    expect(parseFederatedIdps(undefined)).toEqual([]);
  });
});

describe('Per-IdP Hosted UI forwarding (getOAuthSignInUrl)', () => {
  const oauthConfig = {
    region: 'us-east-1',
    userPoolId: 'us-east-1_TEST',
    userPoolClientId: 'test-client-id',
    identityPoolId: '',
    tokenStorage: 'memory' as const,
    oauth: {
      domain: 'my-domain.auth.us-east-1.amazoncognito.com',
      redirectSignIn: 'http://localhost:5173/auth/callback',
      redirectSignOut: 'http://localhost:5173/',
      scopes: ['openid', 'email', 'profile'],
    },
  };

  it('forwards each configured IdP name verbatim as identity_provider', async () => {
    const { CognitoAuthProvider } = await import('../../providers/CognitoAuthProvider');
    const provider = new CognitoAuthProvider(oauthConfig);

    await fc.assert(
      fc.asyncProperty(idpNameArb, async (idpName) => {
        const rawUrl = await provider.getOAuthSignInUrl(idpName);
        const url = new URL(rawUrl);
        // The button for IdP <idpName> routes the Hosted UI to exactly that provider.
        expect(url.searchParams.get('identity_provider')).toBe(idpName);
        expect(url.origin + url.pathname).toBe(
          'https://my-domain.auth.us-east-1.amazoncognito.com/oauth2/authorize'
        );
        expect(url.searchParams.get('code_challenge')).toBeTruthy();
        expect(url.searchParams.get('state')).toBeTruthy();
      }),
      { numRuns: 100 }
    );
  });

  it('fails closed when OAuth is not configured (no redirect target built)', async () => {
    const { CognitoAuthProvider } = await import('../../providers/CognitoAuthProvider');
    const provider = new CognitoAuthProvider({ ...oauthConfig, oauth: undefined });
    await expect(provider.getOAuthSignInUrl('okta-corp')).rejects.toMatchObject({
      code: 'UNKNOWN_ERROR',
    });
  });
});
