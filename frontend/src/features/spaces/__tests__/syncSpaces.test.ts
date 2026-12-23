/**
 * The sync step: `extensions/spaces/<id>/<version>/` -> `frontend/src/spaces/<id>/`.
 *
 * Each test builds a throwaway repo (an `extensions/` folder and a `frontend/` folder) in a
 * temp directory and runs the real `syncSpaces`, so nothing here touches the real copy.
 */
import {
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import process from 'node:process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  SUPPORTED_KEYWORDS,
  moveDir,
  stageDirs,
  syncSpaces,
  validateSchema,
} from '../../../../scripts/sync-spaces.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REAL_SCHEMA = join(HERE, '../../../../../extensions/spaces/space-manifest.schema.json');

const MANIFEST = {
  id: 'demo',
  name: 'Demo',
  icon: 'Sparkles',
  description: 'A demo Space.',
  version: '1.0.0',
  entry: 'src/index.tsx',
  scopes: ['assets:read'],
  handles: [],
  example: false,
  accent: 'teal',
  tagline: 'A short line',
};

let repo: string;
let frontend: string;

function addSpace(
  root: string,
  id: string,
  version: string,
  patch: Record<string, unknown> = {},
  files: Record<string, string> = {}
) {
  const dir = join(root, id, version);
  mkdirSync(join(dir, 'src'), { recursive: true });
  const manifest = { ...MANIFEST, id, version, ...patch };
  writeFileSync(join(dir, 'space-manifest.json'), JSON.stringify(manifest));
  writeFileSync(join(dir, 'src', 'index.tsx'), `export default () => null; // ${id} ${version}\n`);
  writeFileSync(join(dir, 'release.yaml'), 'notes: x\n');
  writeFileSync(join(dir, '..', 'README.md'), `# ${id}\n`);
  for (const [name, text] of Object.entries(files)) {
    mkdirSync(dirname(join(dir, name)), { recursive: true });
    writeFileSync(join(dir, name), text);
  }
}

const spacesRoot = () => join(repo, 'extensions', 'spaces');
const generated = () => join(frontend, 'src', 'spaces');
const run = (opts: Record<string, unknown> = {}) =>
  syncSpaces({ repoRoot: repo, frontendDir: frontend, ...opts });

function tree(dir: string, base = dir, out: Record<string, string> = {}): Record<string, string> {
  for (const e of readdirSync(dir, { withFileTypes: true }).sort((a, b) =>
    a.name.localeCompare(b.name)
  )) {
    const full = join(dir, e.name);
    if (e.isDirectory()) tree(full, base, out);
    else out[full.slice(base.length + 1)] = readFileSync(full, 'utf8');
  }
  return out;
}

beforeEach(() => {
  repo = mkdtempSync(join(tmpdir(), 'spaces-sync-'));
  frontend = join(repo, 'frontend');
  mkdirSync(join(frontend, 'src'), { recursive: true });
  mkdirSync(spacesRoot(), { recursive: true });
  cpSync(REAL_SCHEMA, join(spacesRoot(), 'space-manifest.schema.json'));
  writeFileSync(join(spacesRoot(), 'first-party.yaml'), 'first_party:\n  - agents\n  - console\n');
});

afterEach(() => rmSync(repo, { recursive: true, force: true }));

describe('syncSpaces', () => {
  it('copies the highest version, comparing numbers not strings (1.10.0 beats 1.9.0)', () => {
    addSpace(spacesRoot(), 'demo', '1.9.0');
    addSpace(spacesRoot(), 'demo', '1.10.0');
    addSpace(spacesRoot(), 'demo', '1.2.0');
    expect(run().spaces).toEqual(['demo']);
    expect(readFileSync(join(generated(), 'demo/src/index.tsx'), 'utf8')).toContain('demo 1.10.0');
    expect(
      JSON.parse(readFileSync(join(generated(), 'demo/space-manifest.json'), 'utf8')).version
    ).toBe('1.10.0');
  });

  it('does not copy the release record or the README', () => {
    addSpace(spacesRoot(), 'demo', '1.0.0');
    run();
    expect(existsSync(join(generated(), 'demo/release.yaml'))).toBe(false);
    expect(existsSync(join(generated(), 'demo/README.md'))).toBe(false);
  });

  it('replaces the folder wholesale: a Space removed from extensions disappears', () => {
    addSpace(spacesRoot(), 'one', '1.0.0');
    addSpace(spacesRoot(), 'two', '1.0.0');
    run();
    expect(readdirSync(generated())).toEqual(['one', 'two']);
    rmSync(join(spacesRoot(), 'two'), { recursive: true });
    writeFileSync(join(generated(), 'stray.txt'), 'hand edit');
    run();
    expect(readdirSync(generated())).toEqual(['one']);
  });

  it('gives the same bytes on a second run, whatever order the folders were made in', () => {
    addSpace(spacesRoot(), 'bravo', '1.0.0', {}, { 'src/b.ts': 'b', 'src/a.ts': 'a' });
    addSpace(spacesRoot(), 'alpha', '1.0.0', {}, { 'locales/en.json': '{}' });
    run();
    const first = tree(generated());
    const second = (run(), tree(generated()));
    expect(second).toEqual(first);
    expect(Object.keys(first)).toEqual([...Object.keys(first)].sort((a, b) => a.localeCompare(b)));

    // A second repo built in the opposite order produces the same bytes.
    const other = mkdtempSync(join(tmpdir(), 'spaces-sync-'));
    try {
      mkdirSync(join(other, 'frontend/src'), { recursive: true });
      mkdirSync(join(other, 'extensions/spaces'), { recursive: true });
      cpSync(REAL_SCHEMA, join(other, 'extensions/spaces/space-manifest.schema.json'));
      writeFileSync(
        join(other, 'extensions/spaces/first-party.yaml'),
        'first_party:\n  - agents\n'
      );
      addSpace(join(other, 'extensions/spaces'), 'alpha', '1.0.0', {}, { 'locales/en.json': '{}' });
      addSpace(
        join(other, 'extensions/spaces'),
        'bravo',
        '1.0.0',
        {},
        { 'src/a.ts': 'a', 'src/b.ts': 'b' }
      );
      syncSpaces({ repoRoot: other, frontendDir: join(other, 'frontend') });
      expect(tree(join(other, 'frontend/src/spaces'))).toEqual(first);
    } finally {
      rmSync(other, { recursive: true, force: true });
    }
  });

  it('writes no timestamp or run-specific text into the copy', () => {
    addSpace(spacesRoot(), 'demo', '1.0.0');
    run();
    const all = Object.values(tree(generated())).join('\n');
    expect(all).not.toMatch(/\d{4}-\d{2}-\d{2}T\d{2}:/);
    expect(all).not.toContain(String(process.pid));
  });

  it('leaves no staging folder behind', () => {
    addSpace(spacesRoot(), 'demo', '1.0.0');
    run();
    expect(readdirSync(join(frontend, 'src'))).toEqual(['spaces']);
  });

  it('skips a symbolic link inside a Space and warns, naming the link', () => {
    addSpace(spacesRoot(), 'demo', '1.0.0', {}, { 'src/real.ts': 'real' });
    const outside = join(repo, 'outside.txt');
    writeFileSync(outside, 'secret outside the Space');
    symlinkSync(outside, join(spacesRoot(), 'demo/1.0.0/src/link.ts'));
    symlinkSync(join(spacesRoot(), 'demo/1.0.0/src'), join(spacesRoot(), 'demo/1.0.0/dirlink'));
    const result = run();
    expect(existsSync(join(generated(), 'demo/src/real.ts'))).toBe(true);
    expect(existsSync(join(generated(), 'demo/src/link.ts'))).toBe(false);
    expect(existsSync(join(generated(), 'demo/dirlink'))).toBe(false);
    const text = result.warnings.join('\n');
    expect(text).toMatch(/symbolic link .*demo\/1\.0\.0\/src\/link\.ts.* skipped/);
    expect(text).toMatch(/symbolic link .*demo\/1\.0\.0\/dirlink.* skipped/);
  });

  it('skips examples only when asked', () => {
    addSpace(spacesRoot(), 'real', '1.0.0');
    addSpace(spacesRoot(), 'sample', '1.0.0', { example: true });
    expect(run().spaces).toEqual(['real', 'sample']);
    expect(run({ excludeExamples: true }).spaces).toEqual(['real']);
    expect(existsSync(join(generated(), 'sample'))).toBe(false);
  });

  it('drops a customer Space that has a first-party id, with a warning', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0');
    const customer = join(repo, 'customer');
    addSpace(customer, 'agents', '9.0.0');
    addSpace(customer, 'console', '9.0.0');
    addSpace(customer, 'mine', '1.0.0');
    const result = run({ customerRoots: [customer] });
    expect(result.spaces).toEqual(['agents', 'mine']);
    expect(result.warnings.join('\n')).toMatch(/customer Space "agents" dropped/);
    expect(result.warnings.join('\n')).toMatch(/customer Space "console" dropped/);
    expect(readFileSync(join(generated(), 'agents/src/index.tsx'), 'utf8')).toContain(
      'agents 1.0.0'
    );
  });

  it('leaves the copy alone and succeeds when extensions/ is missing', () => {
    mkdirSync(generated(), { recursive: true });
    writeFileSync(join(generated(), 'keep.txt'), 'kept');
    rmSync(join(repo, 'extensions'), { recursive: true });
    const result = run();
    expect(result.status).toBe('no-extensions');
    expect(readFileSync(join(generated(), 'keep.txt'), 'utf8')).toBe('kept');
  });

  it('produces an empty copy when extensions/ exists but holds no Spaces', () => {
    mkdirSync(generated(), { recursive: true });
    writeFileSync(join(generated(), 'old.txt'), 'x');
    rmSync(spacesRoot(), { recursive: true });
    expect(run()).toMatchObject({ status: 'synced', spaces: [] });
    expect(existsSync(generated())).toBe(false);
  });

  describe('a manifest that fails the schema fails the sync and writes nothing', () => {
    const bad: Array<[string, Record<string, unknown>]> = [
      ['unknown key', { extra: 1 }],
      ['accent not in the eight', { accent: 'magenta' }],
      ['tagline too long', { tagline: 'x'.repeat(41) }],
      ['description too long', { description: 'x'.repeat(201) }],
      ['id with uppercase', { id: 'Demo' }],
      ['entry elsewhere', { entry: 'src/other.tsx' }],
      ['scope shape', { scopes: ['Assets:Read'] }],
      ['handle kind', { handles: [{ kind: 'video', route: '/x' }] }],
      ['example not boolean', { example: 'yes' }],
    ];
    for (const [name, patch] of bad) {
      it(name, () => {
        addSpace(spacesRoot(), 'good', '1.0.0');
        run();
        const before = tree(generated());
        addSpace(spacesRoot(), 'bad', '1.0.0', patch);
        // An id that does not match the folder is also an error, so patch the folder-matching case too.
        expect(() => run()).toThrow(/invalid; nothing was written/);
        expect(tree(generated())).toEqual(before);
      });
    }

    it('missing manifest, invalid JSON, id or version differing from the folder, missing entry', () => {
      addSpace(spacesRoot(), 'good', '1.0.0');
      run();
      const before = tree(generated());
      const cases: Array<() => void> = [
        () => rmSync(join(spacesRoot(), 'bad/1.0.0/space-manifest.json')),
        () => writeFileSync(join(spacesRoot(), 'bad/1.0.0/space-manifest.json'), '{nope'),
        () =>
          writeFileSync(
            join(spacesRoot(), 'bad/1.0.0/space-manifest.json'),
            JSON.stringify({ ...MANIFEST, id: 'other', version: '1.0.0' })
          ),
        () =>
          writeFileSync(
            join(spacesRoot(), 'bad/1.0.0/space-manifest.json'),
            JSON.stringify({ ...MANIFEST, id: 'bad', version: '1.0.1' })
          ),
        () => rmSync(join(spacesRoot(), 'bad/1.0.0/src/index.tsx')),
      ];
      for (const breakIt of cases) {
        rmSync(join(spacesRoot(), 'bad'), { recursive: true, force: true });
        addSpace(spacesRoot(), 'bad', '1.0.0');
        breakIt();
        expect(() => run()).toThrow(/invalid; nothing was written/);
        expect(tree(generated())).toEqual(before);
      }
    });

    it('a Space named shell fails, first party or customer; names that merely contain it pass', () => {
      addSpace(spacesRoot(), 'shell', '1.0.0');
      expect(() => run()).toThrow(/invalid; nothing was written/);
      rmSync(join(spacesRoot(), 'shell'), { recursive: true });

      const customer = join(repo, 'customer');
      addSpace(customer, 'shell', '1.0.0');
      expect(() => run({ customerRoots: [customer] })).toThrow(/invalid/);
      rmSync(join(customer, 'shell'), { recursive: true });

      addSpace(spacesRoot(), 'shell-two', '1.0.0');
      addSpace(customer, 'my-shell', '1.0.0');
      expect(run({ customerRoots: [customer] }).spaces).toEqual(
        expect.arrayContaining(['shell-two', 'my-shell'])
      );
    });

    it('a customer Space with a bad manifest also fails', () => {
      const customer = join(repo, 'customer');
      addSpace(customer, 'mine', '1.0.0', { accent: 'magenta' });
      expect(() => run({ customerRoots: [customer] })).toThrow(/invalid/);
    });
  });
});

describe('the check is derived from the generated schema', () => {
  const schema = JSON.parse(readFileSync(REAL_SCHEMA, 'utf8'));

  it('every keyword the committed schema uses is one the check enforces', () => {
    const used = new Set<string>();
    const walk = (node: unknown, inProperties = false) => {
      if (Array.isArray(node)) return node.forEach((n) => walk(n));
      if (node && typeof node === 'object') {
        for (const [k, v] of Object.entries(node)) {
          // Names under `properties` and `$defs` are data, not keywords.
          if (!inProperties) used.add(k);
          walk(v, k === 'properties' || k === '$defs');
        }
      }
    };
    walk(schema);
    const unsupported = [...used].filter((k) => !SUPPORTED_KEYWORDS.has(k));
    // `inProperties` skips names directly under properties/$defs, but their children are keywords again.
    expect(unsupported).toEqual([]);
  });

  it('refuses a schema keyword it cannot enforce, instead of passing silently', () => {
    expect(() => validateSchema('x', { type: 'string', format: 'email' })).toThrow(/cannot check/);
  });

  it('takes the accent colours from the schema, not from a copy', () => {
    const accents: string[] = schema.properties.accent.enum;
    expect(accents).toEqual(['teal', 'amber', 'violet', 'rose', 'coral', 'blue', 'green', 'slate']);
    for (const accent of accents)
      expect(validateSchema({ ...MANIFEST, accent }, schema)).toEqual([]);
    expect(validateSchema({ ...MANIFEST, accent: 'magenta' }, schema)).not.toEqual([]);
  });

  it('accepts the fixture manifest and requires every field the model requires', () => {
    expect(validateSchema(MANIFEST, schema)).toEqual([]);
    for (const key of schema.required as string[]) {
      const rest = Object.fromEntries(Object.entries(MANIFEST).filter(([k]) => k !== key));
      expect(validateSchema(rest, schema).join()).toContain(`missing "${key}"`);
    }
  });
});

describe('strings of a first-party Space', () => {
  const en = JSON.stringify({ A: { ONE: 'one', TWO: 'two' } });
  const fr = JSON.stringify({ A: { ONE: 'un', TWO: 'deux' } });

  it('copies the locales folder with the Space', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0', {}, { 'locales/en.json': en, 'locales/fr.json': fr });
    run();
    expect(readFileSync(join(generated(), 'agents/locales/fr.json'), 'utf8')).toBe(fr);
  });

  it('fails the sync, and writes nothing, when French lacks a key English has', () => {
    addSpace(
      spacesRoot(),
      'agents',
      '1.0.0',
      {},
      { 'locales/en.json': en, 'locales/fr.json': JSON.stringify({ A: { ONE: 'un' } }) }
    );
    expect(() => run()).toThrow(/agents.*A\.TWO.*fr\.json|fr\.json.*A\.TWO/s);
    expect(existsSync(generated())).toBe(false);
  });

  it('fails the sync when French has a key English lacks', () => {
    addSpace(
      spacesRoot(),
      'agents',
      '1.0.0',
      {},
      {
        'locales/en.json': en,
        'locales/fr.json': JSON.stringify({ A: { ONE: 'un', TWO: 'd', X: 'x' } }),
      }
    );
    expect(() => run()).toThrow(/A\.X/);
  });

  it('fails the sync when the French file is missing', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0', {}, { 'locales/en.json': en });
    expect(() => run()).toThrow(/fr\.json/);
  });

  it('fails the sync when a strings file is not valid JSON', () => {
    addSpace(
      spacesRoot(),
      'agents',
      '1.0.0',
      {},
      { 'locales/en.json': en, 'locales/fr.json': '{' }
    );
    expect(() => run()).toThrow(/fr\.json.*not valid JSON/);
  });

  it('does not require French of a Space that is not first-party', () => {
    addSpace(spacesRoot(), 'mine', '1.0.0', {}, { 'locales/en.json': en });
    expect(run().spaces).toEqual(['mine']);
  });

  it('does not ask a first-party Space with no locales folder for strings', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0');
    expect(run().spaces).toEqual(['agents']);
  });
});

describe('where the sync stages its copy', () => {
  // The UI source asset and the repo-root assets walk `frontend/`, and both exclude
  // `node_modules`. A staging folder under `frontend/src` is walked, and a second sync that
  // stages at the same moment makes the walk fail with ENOENT.
  const leftovers = () =>
    [join(frontend, 'src'), join(frontend, 'node_modules')]
      .filter((d) => existsSync(d))
      .flatMap((d) => readdirSync(d).filter((n) => n.startsWith('.spaces-')));

  it('stages and parks the old copy under node_modules, never under src', () => {
    const { stage, old } = stageDirs(frontend, 4242);
    for (const dir of [stage, old]) {
      expect(dir.startsWith(join(frontend, 'node_modules') + '/')).toBe(true);
      expect(dir.startsWith(join(frontend, 'src') + '/')).toBe(false);
    }
    expect(stage).not.toBe(old);
  });

  it('leaves nothing behind after a sync that wrote the copy', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0');
    run();
    expect(leftovers()).toEqual([]);
  });

  it('leaves nothing behind after a sync that replaced a different copy', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0');
    run();
    addSpace(spacesRoot(), 'agents', '1.1.0');
    run();
    expect(leftovers()).toEqual([]);
    expect(readFileSync(join(generated(), 'agents/src/index.tsx'), 'utf8')).toContain('1.1.0');
  });

  it('leaves nothing behind, and writes nothing, after a sync that failed validation', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0', { accent: 'not-a-colour' });
    expect(() => run()).toThrow(/invalid/);
    expect(leftovers()).toEqual([]);
    expect(existsSync(generated())).toBe(false);
  });

  it('does not leave an empty node_modules it had to create', () => {
    addSpace(spacesRoot(), 'agents', '1.0.0');
    run();
    expect(existsSync(join(frontend, 'node_modules'))).toBe(false);
  });

  it('keeps an existing node_modules as it was', () => {
    mkdirSync(join(frontend, 'node_modules', 'pkg'), { recursive: true });
    addSpace(spacesRoot(), 'agents', '1.0.0');
    run();
    expect(existsSync(join(frontend, 'node_modules', 'pkg'))).toBe(true);
  });

  it('copies instead when the rename would cross a filesystem', () => {
    const from = join(repo, 'from');
    const to = join(repo, 'to');
    mkdirSync(join(from, 'a'), { recursive: true });
    writeFileSync(join(from, 'a', 'f.txt'), 'x');
    const exdev = () => {
      throw Object.assign(new Error('cross-device link'), { code: 'EXDEV' });
    };
    moveDir(from, to, exdev);
    expect(readFileSync(join(to, 'a', 'f.txt'), 'utf8')).toBe('x');
    expect(existsSync(from)).toBe(false);
  });

  it('passes on any other rename error', () => {
    const boom = () => {
      throw Object.assign(new Error('nope'), { code: 'EACCES' });
    };
    expect(() => moveDir(repo, join(repo, 'x'), boom)).toThrow('nope');
  });
});
