/**
 * Password reset and password change run on the server.
 *
 * The browser goes through `password-reset/*` and `me/account/change-password`; the
 * Media Lake API calls Cognito. This scans `frontend/src` and fails if any source
 * file imports Cognito's password operations from the Amplify SDK.
 */

import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as path from 'path';
import { fileURLToPath } from 'url';

const SRC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..');

/** Amplify's wrappers for ForgotPassword, ConfirmForgotPassword and ChangePassword. */
const PASSWORD_OPERATIONS = ['resetPassword', 'confirmResetPassword', 'updatePassword'];

function sourceFiles(dir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      if (entry.name !== '__tests__' && entry.name !== 'node_modules') sourceFiles(full, out);
    } else if (/\.(ts|tsx)$/.test(entry.name) && !/\.test\.tsx?$/.test(entry.name)) {
      out.push(full);
    }
  }
  return out;
}

function amplifyAuthImports(source: string): string[] {
  const names: string[] = [];
  const pattern = /import\s*\{([^}]*)\}\s*from\s*['"]aws-amplify\/auth['"]/g;
  for (const match of source.matchAll(pattern)) {
    for (const part of match[1].split(',')) {
      const name = part
        .trim()
        .split(/\s+as\s+/)[0]
        ?.replace(/^type\s+/, '');
      if (name) names.push(name);
    }
  }
  return names;
}

describe('password operations stay on the server', () => {
  it('no frontend source imports a Cognito password operation', () => {
    const offenders = sourceFiles(SRC).flatMap((file) =>
      amplifyAuthImports(fs.readFileSync(file, 'utf8'))
        .filter((name) => PASSWORD_OPERATIONS.includes(name))
        .map((name) => `${path.relative(SRC, file)}: ${name}`)
    );
    expect(offenders).toEqual([]);
  });

  it('the scan sees the Amplify imports that do exist', () => {
    const provider = fs.readFileSync(
      path.join(SRC, 'features/auth/providers/CognitoAuthProvider.ts'),
      'utf8'
    );
    expect(amplifyAuthImports(provider)).toContain('fetchAuthSession');
  });
});
