/**
 * The collections update hook must use the verb the API actually exposes.
 *
 * `createResourceHooks` defaults `updateMethod` to **PATCH**. The collections API
 * exposes **PUT** `/collections/{id}` and has no PATCH route, so with the default
 * every update was rejected at API Gateway *before reaching the Lambda* — the
 * rename silently did nothing and the service logs showed no request at all,
 * which is a genuinely hard failure to diagnose from the outside.
 *
 * Found by driving the real UI against the deployed environment.
 *
 * Both halves are asserted from source, and that is deliberate: the pair is what
 * matters. Checking only our own config would still pass if the backend moved to
 * PATCH; checking only the backend would not notice the client drifting. A
 * runtime assertion was tried first and is not viable here — the factory captures
 * the `api` module at load time, so mocking it after the fact intercepts nothing.
 */

import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

// ESM: __dirname is not defined, and the lint config enforces that.
const HERE = dirname(fileURLToPath(import.meta.url));
const CLIENT_CONFIG = resolve(HERE, '../index.ts');
const ROUTE_PERMISSIONS = resolve(
  HERE,
  '../../../../../../backend/src/auth/custom_authorizer/route_permissions.py'
);

function read(path: string): string | null {
  try {
    return readFileSync(path, 'utf8');
  } catch {
    return null;
  }
}

describe('collections update verb', () => {
  it('the client is configured to send PUT', () => {
    const source = read(CLIENT_CONFIG);
    expect(source, 'collections api module should be readable').not.toBeNull();
    // The factory default is PATCH, so this must be set explicitly.
    expect(source).toMatch(/updateMethod:\s*'put'/);
  });

  it('the backend exposes PUT and not PATCH for a single collection', () => {
    const source = read(ROUTE_PERMISSIONS);
    if (source === null) {
      // Frontend-only checkout; the client-side assertion above still holds.
      return;
    }
    expect(source).toContain('("PUT", "collections/*")');
    expect(source).not.toContain('("PATCH", "collections/*")');
  });
});
