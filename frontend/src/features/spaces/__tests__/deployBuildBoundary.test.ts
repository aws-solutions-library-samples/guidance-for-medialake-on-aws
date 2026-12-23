/**
 * The deploy build's type check (`tsconfig.build.json`, run by `pnpm run build`) must hold on the
 * source CodeBuild gets: the `frontend/` folder alone, with no `extensions/` and nothing above it.
 *
 * Test files are left out of that check (they are never bundled), so a test may import from the
 * repository root. Every other file the check reads must stay inside `frontend/`. This test lists
 * the files the build config reads and fails, naming the file and the import, for one that reaches
 * outside. The everyday check (`tsconfig.json`, `pnpm typecheck`) still reads the test files.
 */
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const FRONTEND = join(dirname(fileURLToPath(import.meta.url)), '../../../..');
const scripts: Record<string, string> = JSON.parse(
  readFileSync(join(FRONTEND, 'package.json'), 'utf8')
).scripts;

const isInside = (root: string, file: string) => {
  const rel = relative(root, file);
  return rel !== '' && !rel.startsWith('..') && !rel.startsWith(sep) && !/^[A-Za-z]:/.test(rel);
};

function parseConfig(root: string, name: string) {
  const configPath = join(root, name);
  const read = ts.readConfigFile(configPath, ts.sys.readFile);
  expect(read.error, `${name} reads`).toBeUndefined();
  return ts.parseJsonConfigFileContent(read.config, ts.sys, root);
}

/**
 * Imports of the given files that land outside `root`: one line per import, naming the file.
 * A relative import is judged by its path (it may not resolve at all, which is the failure being
 * looked for); any other import by where it resolves. Packages under `node_modules` are fine.
 */
function reachingOutside(root: string, files: string[], options: ts.CompilerOptions): string[] {
  const problems: string[] = [];
  for (const file of files) {
    const info = ts.preProcessFile(readFileSync(file, 'utf8'), true, true);
    const specifiers = [...info.importedFiles, ...info.referencedFiles].map((f) => f.fileName);
    for (const specifier of specifiers) {
      let target: string | undefined;
      if (specifier.startsWith('.')) target = resolve(dirname(file), specifier);
      else {
        target = ts.resolveModuleName(specifier, file, options, ts.sys).resolvedModule
          ?.resolvedFileName;
      }
      if (!target || target.includes(`${sep}node_modules${sep}`)) continue;
      if (!isInside(root, target)) {
        problems.push(`${relative(root, file)} imports '${specifier}', outside ${root}`);
      }
    }
  }
  return problems;
}

describe('the deploy build type check reads only files inside frontend/', () => {
  const parsed = parseConfig(FRONTEND, 'tsconfig.build.json');
  const files = parsed.fileNames.map((f) => resolve(f));
  const rel = (f: string) => relative(FRONTEND, f).split(sep).join('/');

  it('reads no file that reaches outside frontend/', () => {
    expect(reachingOutside(FRONTEND, files, parsed.options)).toEqual([]);
  });

  it('reads the Spaces and the application source', () => {
    const names = files.map(rel);
    expect(names.some((n) => /^src\/spaces\/[^/]+\/src\//.test(n))).toBe(true);
    expect(names.some((n) => n.startsWith('src/features/spaces/'))).toBe(true);
    expect(names).toContain('src/main.tsx');
  });

  it('leaves the test files out, and only those', () => {
    const names = files.map(rel);
    expect(names.filter((n) => /(^|\/)__tests__\/|\.(test|spec)\.tsx?$/.test(n))).toEqual([]);
    const all = parseConfig(FRONTEND, 'tsconfig.json').fileNames.map((f) => rel(resolve(f)));
    const dropped = all.filter((n) => !names.includes(n));
    expect(dropped.length).toBeGreaterThan(0);
    expect(dropped.filter((n) => !/(^|\/)__tests__\/|\.(test|spec)\.tsx?$/.test(n))).toEqual([]);
  });

  it('the everyday type check still reads the test files', () => {
    const everyday = parseConfig(FRONTEND, 'tsconfig.json').fileNames.map((f) => rel(resolve(f)));
    expect(everyday.some((n) => n.includes('/__tests__/'))).toBe(true);
    expect(everyday.some((n) => /\.test\.tsx?$/.test(n))).toBe(true);
    for (const name of ['typecheck', 'typecheck:full']) {
      expect(scripts[name]).toContain('tsc --noEmit -p tsconfig.json');
      expect(scripts[name]).not.toContain('tsconfig.build.json');
    }
  });

  it('the deploy build is the one that uses the build config', () => {
    for (const name of ['build', 'build:full']) {
      expect(scripts[name]).toContain('tsc --noEmit -p tsconfig.build.json');
      expect(scripts[name]).not.toMatch(/-p tsconfig\.json/);
    }
  });

  it('the build config only drops files; it does not turn a check off', () => {
    const base = parseConfig(FRONTEND, 'tsconfig.json');
    expect(parsed.options.strict).toBe(true);
    expect(parsed.options.noEmit).toBe(true);
    expect(parsed.options.skipLibCheck).toBe(base.options.skipLibCheck);
    expect(parsed.options.noUnusedLocals).toBe(true);
    expect(parsed.options.paths).toEqual(base.options.paths);
  });
});

describe('the guard itself', () => {
  const make = (files: Record<string, string>) => {
    const root = mkdtempSync(join(tmpdir(), 'deploy-guard-'));
    const paths = Object.entries(files).map(([name, text]) => {
      const file = join(root, 'frontend', name);
      mkdirSync(dirname(file), { recursive: true });
      writeFileSync(file, text);
      return file;
    });
    return { root, front: join(root, 'frontend'), paths };
  };
  const options: ts.CompilerOptions = { moduleResolution: ts.ModuleResolutionKind.Bundler };

  it('names a file that imports from the repository root, even when it does not resolve', () => {
    const { root, front, paths } = make({
      'src/helper.ts': "import { x } from '../../extensions/spaces/library/1.0.0/src/paths';\n",
      'src/data.ts': "import d from '../../extensions/nodes/a/b.json';\n",
      'src/ok.ts': "import { y } from './helper';\nimport z from './inner/z.json';\n",
    });
    try {
      const got = reachingOutside(front, paths, options);
      expect(got).toHaveLength(2);
      expect(got[0]).toContain('src/helper.ts');
      expect(got[0]).toContain('../../extensions/spaces/library');
      expect(got[1]).toContain('src/data.ts');
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it('accepts files that stay inside', () => {
    const { root, front, paths } = make({
      'src/a.ts': "import { b } from './b';\nexport { c } from '../lib/c';\nimport('./lazy');\n",
    });
    try {
      expect(reachingOutside(front, paths, options)).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
