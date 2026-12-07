/**
 * The action mutations must unwrap the API envelope.
 *
 * `createFlexibleActionMutation` hands `transformResponse` the WHOLE
 * `{ data, meta }` response, not the payload. Omitting the unwrap is silent: the
 * request returns 200, the mutation resolves, and the caller reads `undefined`
 * off the envelope — so the UI simply renders nothing with no error anywhere.
 *
 * That shipped once (Validate returned 200 and the result never appeared), so the
 * contract is pinned here rather than left to review.
 */

import { describe, expect, it } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// `__dirname` does not exist under ESM, which is how vitest loads this file.
const HERE = path.dirname(fileURLToPath(import.meta.url));
const API_SOURCE = fs.readFileSync(path.resolve(HERE, '../api/index.ts'), 'utf-8');

/**
 * Split the module on `createFlexibleActionMutation` and read each config's
 * fields from the text that follows. Deliberately not brace-matching: the
 * generic type-argument list contains braces of its own, which made a naive
 * matcher run past the end of the config object.
 */
function actionMutationBlocks(source: string): { name: string; body: string }[] {
  // Skip the chunk after the IMPORT of the same name — it would otherwise
  // double-count the first config object.
  return source
    .split('createFlexibleActionMutation')
    .slice(1)
    .filter((chunk) => chunk.trimStart().startsWith('<') || chunk.trimStart().startsWith('('))
    .map((chunk) => {
      // Each config ends at the `});` that closes the hook call.
      const body = chunk.slice(0, chunk.indexOf('});') + 3);
      const name = body.match(/name:\s*'([^']+)'/)?.[1];
      return name ? { name, body } : null;
    })
    .filter((entry): entry is { name: string; body: string } => entry !== null);
}

describe('search profile action mutations', () => {
  const blocks = actionMutationBlocks(API_SOURCE);

  it('finds every action mutation', () => {
    expect(blocks.map((b) => b.name).sort()).toEqual([
      'ArchiveSearchProfile',
      'PublishSearchProfile',
      'SetDefaultSearchProfile',
      'ValidateSearchProfile',
    ]);
  });

  it.each(blocks.map((b) => [b.name, b.body] as const))(
    '%s unwraps the response envelope',
    (_name, body) => {
      expect(body).toContain('transformResponse');
      // Reading `.data` is the whole point — without it the caller gets the
      // envelope and every field reads undefined.
      expect(body).toMatch(/\.data\b/);
    }
  );

  it('uses uppercase HTTP methods, which is what the factory accepts', () => {
    // 'post' silently falls through to the factory's default rather than
    // erroring, so a lowercase method is easy to miss in review.
    for (const { body } of blocks) {
      const method = body.match(/method:\s*'([^']+)'/)?.[1];
      if (method) expect(method).toBe(method.toUpperCase());
    }
  });

  it('targets the config service, not the search service', () => {
    // Profiles are AUTHORED in config (which owns tenant settings); search only
    // reads them from an event-fed projection.
    expect(API_SOURCE).toContain("'config/settings/search/profiles'");
    expect(API_SOURCE).not.toContain("'search/settings/profiles'");
  });
});
