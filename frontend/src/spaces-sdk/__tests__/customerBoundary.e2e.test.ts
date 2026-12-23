/**
 * The customer import boundary, end to end: the real sync step copies a customer Space into
 * a scratch project, the real `eslint.config.js` lints the copy, and the bundler's own
 * resolver and a real build load it. The question for every file a Space can carry: can it
 * make the bundle contain application code?
 *
 * The answer must be "no" because the sync step refuses the file, because the lint rule
 * refuses what is in it, or because the file stays inside the Space folder (or is not script).
 * `support/cases.mjs` says which for each case, and the `leaks` cases prove the attack is
 * real: without the refusal the bundle holds the application's code.
 *
 * The scenarios run in `support/probe.mjs`, in plain Node: esbuild does not run inside the
 * jsdom test environment.
 */
import { execFileSync } from 'node:child_process';
import { join } from 'node:path';
import process from 'node:process';
import { beforeAll, describe, expect, it } from 'vitest';
import { NON_CODE_EXTENSIONS, SCRIPT_EXTENSIONS } from '../../../scripts/sync-spaces.mjs';
import { CASES } from './support/cases.mjs';
import { FRONTEND_DIR } from './sdkSurface';

interface CaseResult {
  file: string;
  refusal: string | null;
  written: boolean;
  findings: string[];
  bundle: 'marker' | 'clean' | 'failed' | null;
  leakBundle: 'marker' | 'clean' | 'failed' | null;
}
interface Probe {
  nestedRoot: boolean;
  cases: CaseResult[];
  resolveSync: string | null;
  resolve: { spec: string; id: string | null; inside: boolean }[];
  tie: {
    scriptNotLinted: string[];
    firstPartyRule: unknown;
    nonCodeRan: string[];
    mdSyncMessage: string | null;
    mdRan: boolean;
  };
  firstParty: { refusal: string | null; noextWritten: boolean };
  customerRoot: string | null;
  message: string | null;
}

let probe: Probe;
let nested: Probe;

const runProbe = (env: Record<string, string> = {}): Probe => {
  const text = execFileSync(
    process.execPath,
    [join(FRONTEND_DIR, 'src/spaces-sdk/__tests__/support/probe.mjs')],
    {
      cwd: FRONTEND_DIR,
      env: { ...process.env, ...env },
      maxBuffer: 64 * 1024 * 1024,
      encoding: 'utf8',
      timeout: 240_000,
    }
  );
  return JSON.parse(text.split('@@RESULT@@')[1]);
};

beforeAll(() => {
  probe = runProbe();
  nested = runProbe({
    PROBE_NESTED: '1',
    PROBE_ONLY: 'src/up.ts,src/x.ts,src/noext,src/dir/index.ts,src/data.json',
  });
}, 400_000);

describe('what a customer Space can make the bundle load', () => {
  it.each(CASES.map((c) => [c.file] as const))('%s', (file) => {
    const c = CASES.find((x) => x.file === file)!;
    const r = probe.cases.find((x) => x.file === file)!;

    if (c.by === 'sync') {
      expect(r.refusal, 'the sync step refuses it').not.toBeNull();
      expect(r.refusal).toContain(file.split('/').pop()!.slice(0, 4));
      expect(r.written, 'nothing is written when the sync refuses').toBe(false);
      if (c.leaks)
        expect(r.leakBundle, 'without the refusal the bundle holds application code').toBe(
          'marker'
        );
    } else if (c.by === 'scan') {
      // A script file that imports the application: the sync step's import scan refuses it, and
      // the lint rule refuses the same file too (the probe lints the copy the sync refused).
      expect(r.refusal, 'the sync scan refuses it').not.toBeNull();
      expect(r.refusal).toContain(file.split('/').pop()!.slice(0, 4));
      expect(r.written, 'nothing is written when the sync refuses').toBe(false);
      expect(r.findings, 'the lint rule refuses it too').not.toEqual([]);
      if (c.leaks)
        expect(r.leakBundle, 'without the refusal the bundle holds application code').toBe(
          'marker'
        );
    } else if (c.by === 'lint') {
      // Only the lint rule covers it (a worker, import.meta): the sync scan does not.
      expect(r.refusal, 'the sync step accepts it').toBeNull();
      expect(r.findings, 'the lint rule refuses it').not.toEqual([]);
      if (c.leaks)
        expect(r.bundle, 'without the refusal the bundle holds application code').toBe('marker');
    } else {
      // A case that must be accepted: the sync step must not refuse it.
      expect(r.refusal, 'the sync step accepts it').toBeNull();
      expect(r.findings).toEqual([]);
      expect(r.bundle).not.toBe('marker');
    }
  });
});

describe("imports that stay in the folder resolve inside it (the bundler's own resolver)", () => {
  it('the scratch Space syncs', () => expect(probe.resolveSync).toBeNull());

  it.each([
    ['a folder', './dir'],
    ['a folder with a trailing slash', './dir/'],
    ['a nested folder', './dir/deep'],
    ['a file without its extension', './mod'],
    ['json', './data.json'],
    ['css', './s.css'],
    ['png', './i.png'],
    ['svg', './i.svg'],
    ['a path that climbs out and back in', './dir/../mod'],
  ])('%s', (_label, spec) => {
    const r = probe.resolve.find((x) => x.spec === spec)!;
    expect(r.id, spec).toBeTruthy();
    expect(r.inside, `${spec} -> ${r.id}`).toBe(true);
  });

  it.each([['./nothing'], ['./dir/package.json']])('%s does not resolve at all', (spec) => {
    expect(probe.resolve.find((x) => x.spec === spec)!.id).toBeNull();
  });

  it('a path that leaves the folder is the one the lint rule refuses', () => {
    const r = probe.resolve.find((x) => x.spec === '../../shared/api')!;
    expect(r.inside).toBe(false);
  });
});

describe('the two lists are tied to the lint config and the bundler', () => {
  it('every script kind, in every letter case, is linted by the customer rule', () => {
    expect(probe.tie.scriptNotLinted).toEqual([]);
  });

  it('a first-party Space is not linted by it', () => {
    expect(probe.tie.firstPartyRule).toBeNull();
  });

  it('the lists do not overlap, and every non-code kind is read by the bundler as data', () => {
    expect(SCRIPT_EXTENSIONS.filter((e: string) => NON_CODE_EXTENSIONS.includes(e))).toEqual([]);
    expect(probe.tie.nonCodeRan, 'kinds the bundler read as script').toEqual([]);
  });

  it('Markdown is not allowed, because the bundler reads an unknown extension as script', () => {
    expect(probe.tie.mdSyncMessage).toMatch(/probe\.md/);
    expect(probe.tie.mdRan).toBe(true);
  });
});

describe("first-party Spaces keep today's behaviour", () => {
  it('a first-party id may carry any file kind', () => {
    expect(probe.firstParty.refusal).toBeNull();
    expect(probe.firstParty.noextWritten).toBe(true);
  });

  it('a customer root is checked like a customer Space under extensions/spaces', () => {
    expect(probe.customerRoot).toMatch(/customer\[0\]\/evil\/1\.0\.0\/src\/noext/);
  });

  it('names the file and the reason, and lists every refused file', () => {
    for (const part of [
      'a.foo',
      'PACKAGE.JSON',
      'b.md',
      'not an allowed file kind',
      'build tools read',
    ])
      expect(probe.message ?? '').toContain(part);
  });
});

describe('a project that sits under a folder holding /src/spaces/<x>/', () => {
  it('a real scratch project there: the lint rule still refuses a path out of the Space', () => {
    expect(nested.nestedRoot, 'the scratch project sits under /src/spaces/').toBe(true);
    expect(probe.nestedRoot).toBe(false);
    for (const file of ['src/up.ts', 'src/x.ts']) {
      const r = nested.cases.find((x) => x.file === file)!;
      expect(r.refusal, `${file}: the sync scan refuses it there too`).not.toBeNull();
      expect(r.findings, file).not.toEqual([]);
    }
    // What stays inside the folder is accepted by the sync step under that path as well.
    for (const file of ['src/dir/index.ts', 'src/data.json']) {
      const r = nested.cases.find((x) => x.file === file)!;
      expect(r.refusal, `${file}: the sync step accepts it`).toBeNull();
      expect(r.findings, file).toEqual([]);
    }
  });

  it('and the sync step still refuses an unknown kind there', () => {
    expect(nested.cases.find((x) => x.file === 'src/noext')!.refusal).not.toBeNull();
  });
});
