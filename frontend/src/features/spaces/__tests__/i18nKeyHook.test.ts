/**
 * The `i18n-key-sync` hook (`scripts/pre-commit/check-i18n-keys.mjs`) for Spaces.
 *
 * Each case builds a throwaway repo, copies the real hook and the sync script into it (the
 * hook reads its paths relative to its own folder), and runs `node` on it. The generated copy
 * `frontend/src/spaces/` is never scanned; each Space's source under
 * `extensions/spaces/<id>/<version>/` is checked against that Space's own `locales/en.json`,
 * plus the frontend English locale for a first-party Space.
 */
import { execFileSync } from 'node:child_process';
import {
  existsSync,
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  localeProblems,
  readFirstParty,
  spaceSourceDirs,
} from '../../../../scripts/sync-spaces.mjs';

const REAL_REPO = join(dirname(fileURLToPath(import.meta.url)), '../../../../..');

let repo: string;

function put(rel: string, text: string) {
  mkdirSync(dirname(join(repo, rel)), { recursive: true });
  writeFileSync(join(repo, rel), text);
}
const json = (rel: string, value: unknown) => put(rel, JSON.stringify(value));

interface SpaceFiles {
  code?: string;
  en?: Record<string, unknown> | null;
  fr?: Record<string, unknown> | null;
  version?: string;
}

function addSpace(id: string, files: SpaceFiles) {
  const dir = `extensions/spaces/${id}/${files.version ?? '1.0.0'}`;
  put(`${dir}/src/index.tsx`, files.code ?? 'export default () => null;\n');
  if (files.en) json(`${dir}/locales/en.json`, files.en);
  if (files.fr) json(`${dir}/locales/fr.json`, files.fr);
}

function run(): { code: number; out: string } {
  try {
    const out = execFileSync('node', ['scripts/pre-commit/check-i18n-keys.mjs'], {
      cwd: repo,
      encoding: 'utf8',
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    return { code: 0, out };
  } catch (e) {
    const err = e as { status: number; stdout: string; stderr: string };
    return { code: err.status, out: `${err.stdout}${err.stderr}` };
  }
}

const GOOD = { TITLE: { MAIN: 'Hello' } };
const GOOD_FR = { TITLE: { MAIN: 'Bonjour' } };
const USES_MAIN = "const x = t('TITLE.MAIN');\n";

beforeEach(() => {
  repo = mkdtempSync(join(tmpdir(), 'i18n-hook-'));
  mkdirSync(join(repo, 'scripts/pre-commit'), { recursive: true });
  mkdirSync(join(repo, 'frontend/scripts'), { recursive: true });
  copyFileSync(
    join(REAL_REPO, 'scripts/pre-commit/check-i18n-keys.mjs'),
    join(repo, 'scripts/pre-commit/check-i18n-keys.mjs')
  );
  copyFileSync(
    join(REAL_REPO, 'frontend/scripts/sync-spaces.mjs'),
    join(repo, 'frontend/scripts/sync-spaces.mjs')
  );
  json('frontend/src/i18n/locales/en/common.json', { SHELL: { OK: 'Fine' } });
  json('frontend/src/i18n/locales/fr/common.json', { SHELL: { OK: "D'accord" } });
  put('frontend/src/app.ts', 'export {};\n');
  put('extensions/spaces/first-party.yaml', 'first_party:\n  - agents\n');
});

afterEach(() => rmSync(repo, { recursive: true, force: true }));

describe('i18n-key-sync hook: Spaces', () => {
  it('passes when a first-party Space has the same keys in English and French', () => {
    addSpace('agents', { code: USES_MAIN, en: GOOD, fr: GOOD_FR });
    expect(run().code).toBe(0);
  });

  it('fails when the French file lacks a key the English file has', () => {
    addSpace('agents', { code: USES_MAIN, en: { ...GOOD, MORE: { ONE: 'x' } }, fr: GOOD_FR });
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain('MORE.ONE');
    expect(r.out).toContain('agents');
  });

  it('fails when the French file has a key the English file lacks', () => {
    addSpace('agents', { code: USES_MAIN, en: GOOD, fr: { ...GOOD_FR, EXTRA: { ONE: 'x' } } });
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain('EXTRA.ONE');
  });

  it('fails when a first-party Space has an English file and no French file', () => {
    addSpace('agents', { code: USES_MAIN, en: GOOD });
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain('fr.json');
  });

  it('fails when the Space code uses a key defined nowhere', () => {
    addSpace('agents', { code: "t('NOPE.MISSING');\n", en: GOOD, fr: GOOD_FR });
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain('NOPE.MISSING');
  });

  it('fails when the Space code uses a key that is in French only', () => {
    addSpace('agents', {
      code: "t('ONLY.FR');\n",
      en: GOOD,
      fr: { ...GOOD_FR, ONLY: { FR: 'x' } },
    });
    expect(run().code).toBe(1);
  });

  it('lets a first-party Space use a key from the frontend English locale', () => {
    addSpace('agents', { code: "t('SHELL.OK');\n", en: GOOD, fr: GOOD_FR });
    expect(run().code).toBe(0);
  });

  it('fails a first-party Space that uses an unqualified key found only in another shell namespace', () => {
    // useSpaceT falls back to `common` only, so the app would show the raw key.
    json('frontend/src/i18n/locales/en/chat.json', { SESSIONS: { ONLY: 'x' } });
    json('frontend/src/i18n/locales/fr/chat.json', { SESSIONS: { ONLY: 'x' } });
    addSpace('agents', { code: "t('SESSIONS.ONLY');\n", en: GOOD, fr: GOOD_FR });
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain('SESSIONS.ONLY');
  });

  it('accepts a qualified key of another shell namespace when it exists there', () => {
    json('frontend/src/i18n/locales/en/chat.json', { SESSIONS: { TITLE: 'x' } });
    json('frontend/src/i18n/locales/fr/chat.json', { SESSIONS: { TITLE: 'x' } });
    addSpace('agents', { code: "t('chat:SESSIONS.TITLE');\n", en: GOOD, fr: GOOD_FR });
    expect(run().code).toBe(0);
  });

  it('fails a qualified key that is not in the namespace it names', () => {
    json('frontend/src/i18n/locales/en/chat.json', { SESSIONS: { TITLE: 'x' } });
    json('frontend/src/i18n/locales/fr/chat.json', { SESSIONS: { TITLE: 'x' } });
    addSpace('agents', { code: "t('chat:SESSIONS.NOPE');\n", en: GOOD, fr: GOOD_FR });
    expect(run().code).toBe(1);
  });

  it('does not let a Space that is not first-party use a qualified shell key', () => {
    json('frontend/src/i18n/locales/en/chat.json', { SESSIONS: { TITLE: 'x' } });
    json('frontend/src/i18n/locales/fr/chat.json', { SESSIONS: { TITLE: 'x' } });
    addSpace('social', { code: "t('chat:SESSIONS.TITLE');\n", en: GOOD });
    expect(run().code).toBe(1);
  });

  it('does not let any other Space use a key from the frontend English locale', () => {
    addSpace('social', { code: "t('SHELL.OK');\n", en: GOOD });
    const r = run();
    expect(r.code).toBe(1);
    expect(r.out).toContain('SHELL.OK');
  });

  it('does not require French of a Space that is not first-party', () => {
    addSpace('social', { code: USES_MAIN, en: GOOD });
    expect(run().code).toBe(0);
  });

  it('checks the highest version of a Space, which is the one that ships', () => {
    addSpace('agents', { version: '1.9.0', code: USES_MAIN, en: GOOD, fr: GOOD_FR });
    addSpace('agents', { version: '1.10.0', code: "t('NOPE.MISSING');\n", en: GOOD, fr: GOOD_FR });
    expect(run().code).toBe(1);
  });

  it('never scans the generated copy in frontend/src/spaces/', () => {
    addSpace('agents', { code: USES_MAIN, en: GOOD, fr: GOOD_FR });
    put('frontend/src/spaces/agents/src/index.tsx', "t('NOPE.GENERATED');\n");
    expect(run().code).toBe(0);
  });

  it('still fails for a key missing in frontend source', () => {
    addSpace('agents', { code: USES_MAIN, en: GOOD, fr: GOOD_FR });
    put('frontend/src/other.ts', "t('NOPE.SHELL');\n");
    expect(run().code).toBe(1);
  });
});

describe('the Spaces in this repository', () => {
  it('every first-party Space has English and French with the same keys', () => {
    const root = join(REAL_REPO, 'extensions/spaces');
    const firstParty = readFirstParty(join(root, 'first-party.yaml')).ids;
    const spaces = spaceSourceDirs(root).filter((s) => firstParty.has(s.id));
    expect(spaces.map((s) => s.id)).toContain('agents');
    for (const { id, dir } of spaces) expect(localeProblems(dir), id).toEqual([]);
  });

  it('Agents ships both language files', () => {
    for (const lang of ['en', 'fr']) {
      expect(
        existsSync(join(REAL_REPO, `extensions/spaces/agents/1.0.0/locales/${lang}.json`))
      ).toBe(true);
    }
  });
});

describe('the hook file filter in .pre-commit-config.yaml', () => {
  const config = readFileSync(join(REAL_REPO, '.pre-commit-config.yaml'), 'utf8');
  const block = config.slice(config.indexOf('id: i18n-key-sync'));
  const filter = new RegExp(/^\s+files:\s*(\S+)\s*$/m.exec(block)![1]);

  it.each([
    'extensions/spaces/x/1.0.0/locales/fr.json',
    'extensions/spaces/x/1.0.0/locales/en.json',
    'extensions/spaces/x/1.0.0/src/index.tsx',
    'extensions/spaces/first-party.yaml',
    'frontend/src/i18n/locales/en/common.json',
    'frontend/src/app.tsx',
    'scripts/pre-commit/check-i18n-keys.mjs',
    'frontend/scripts/sync-spaces.mjs',
  ])('runs the hook for %s', (file) => {
    expect(filter.test(file)).toBe(true);
  });

  it('does not run the hook for an unrelated file', () => {
    expect(filter.test('backend/src/x.py')).toBe(false);
  });
});
