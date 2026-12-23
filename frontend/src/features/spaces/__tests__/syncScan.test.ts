/**
 * The sync step's scan of a customer Space's script files: imports outside the allowed list and
 * plain direct network calls fail the sync with the file, the line and what to use instead.
 * It guards against mistakes, not against a hostile author (design, "Where the two
 * customer-Space rules are enforced"): only the plain spellings are refused.
 */
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import {
  SCRIPT_EXTENSIONS,
  customerFileProblems,
  scriptProblems,
  syncSpaces,
} from '../../../../scripts/sync-spaces.mjs';

const scan = (text: string, file = 'src/index.tsx') => scriptProblems(file, text);

describe('imports a customer Space may not make', () => {
  it.each([
    ["import x from '@/lib/api';", '@/lib/api'],
    ["import { x } from 'lodash';", 'lodash'],
    ["import 'some-polyfill';", 'some-polyfill'],
    ["export { x } from 'axios';", 'axios'],
    ["export * from '../../other/1.0.0/src/x';", '../../other/1.0.0/src/x'],
    ["import type { T } from '@/types';", '@/types'],
    ["import x from '@medialake/spaces-sdk/internal';", '@medialake/spaces-sdk/internal'],
    ["import x from 'react-dom';", 'react-dom'],
    ["import x from '/abs/path';", '/abs/path'],
    ["import x from 'https://cdn.example/x.js';", 'https://cdn.example/x.js'],
    ["const x = require('fs');", 'fs'],
    ["const m = await import('@/lib/api');", '@/lib/api'],
    ["import x = require('left-pad');", 'left-pad'],
    ["import {\n  a,\n  b,\n} from 'nope';", 'nope'],
  ])('refuses %s', (text, specifier) => {
    const got = scan(text);
    expect(got).toHaveLength(1);
    expect(got[0]).toContain(`src/index.tsx:`);
    expect(got[0]).toContain(`'${specifier}'`);
    expect(got[0]).toMatch(/@medialake\/spaces-sdk/);
  });

  it('names the line of the specifier', () => {
    expect(scan("const a = 1;\n\nimport x from 'nope';\n")[0]).toMatch(/^src\/index\.tsx:3: /);
    expect(scan("import {\n a,\n} from 'nope';")[0]).toMatch(/^src\/index\.tsx:3: /);
  });

  it('a template with no ${} is a name written out, in import() and require()', () => {
    expect(scan('const m = await import(`./x`);')).toEqual([]);
    expect(scan('const m = await import(`nope`);')[0]).toContain("'nope'");
    expect(scan('const m = require(`./x`);')).toEqual([]);
    expect(scan('const m = await import(`./${name}`);')[0]).toMatch(/computed/);
  });

  it('a path that climbs out and comes back in is judged by where it lands', () => {
    expect(scan("import x from '../../b/c/d';", 'src/a/z.ts')).toEqual([]);
    expect(scan("import x from './a/../../../out';", 'src/z.ts')).toHaveLength(1);
    expect(scan("import x from './a/b/../../c';", 'src/z.ts')).toEqual([]);
    expect(scan("import x from '../../../x/../../y';", 'src/a/b.ts')).toHaveLength(1);
    expect(scan("import x from '../../x/../y';", 'src/a/b.ts')).toEqual([]);
  });

  it('refuses a module loaded by a computed name', () => {
    expect(scan('const m = await import(name);')[0]).toMatch(/computed/);
    expect(scan('const m = require(name);')[0]).toMatch(/computed/);
  });

  it('a path that climbs out of the Space folder is refused', () => {
    expect(scan("import x from '../../../up';", 'src/a/b.ts')).toHaveLength(1);
    expect(scan("import x from '../../../../up';", 'src/a/b.ts')).toHaveLength(1);
  });
});

describe('ordinary code a customer Space may write', () => {
  it.each([
    ["import { Button } from '@medialake/spaces-sdk/ui';"],
    ["import { useAsset } from '@medialake/spaces-sdk/media';"],
    ["import { useData } from '@medialake/spaces-sdk/data';"],
    ["import { useT } from '@medialake/spaces-sdk/shell';"],
    ["import { useAgent } from '@medialake/spaces-sdk/agents';"],
    ["import React from 'react';"],
    ["import { jsx } from 'react/jsx-runtime';"],
    ["import { x } from './util';"],
    ["import { x } from '../util';"],
    ["import x from './data.json';"],
    ["import './styles.css';"],
    ["import type { T } from 'react';"],
    ["import type { T } from '@medialake/spaces-sdk/ui';"],
    ["import { type T, x } from './types';"],
    ["export { x } from './x';"],
    ["export type { T } from './types';"],
    ["const m = await import('./lazy');"],
    ["const x = require('./x');"],
    ["const from = 'a'; const y = from;"],
    ['const x = obj.require(name); obj.import(name);'],
    ['const r = await client.fetch(id);'],

    ['const text = `import x from "nope"`;'],
  ])('passes %s', (text) => {
    expect(scan(text)).toEqual([]);
  });

  it('a file in a deeper folder may reach a sibling and the Space root', () => {
    expect(scan("import x from '../util';", 'src/a/b.ts')).toEqual([]);
    expect(scan("import x from '../../space-manifest.json';", 'src/a/b.ts')).toEqual([]);
  });
});

describe('plain direct network calls', () => {
  it.each([
    ['fetch("/api/x");', 'fetch'],
    ['const r = await fetch(url, { method: "POST" });', 'fetch'],
    ['await window.fetch(url);', 'fetch'],
    ['await globalThis.fetch(url);', 'fetch'],
    ['const x = new XMLHttpRequest();', 'XMLHttpRequest'],
    ['const s = new WebSocket("wss://x");', 'WebSocket'],
    ['const s = new EventSource("/stream");', 'EventSource'],
    ['navigator.sendBeacon("/x", data);', 'navigator.sendBeacon'],
    ['window.navigator.sendBeacon("/x", data);', 'navigator.sendBeacon'],
    ['let s: WebSocket | null = null;', 'WebSocket'],
    ['const f = fetch;', 'fetch'],
  ])('refuses %s', (text, word) => {
    const got = scan(text);
    expect(got).toHaveLength(1);
    expect(got[0]).toContain(word);
    expect(got[0]).toMatch(/^src\/index\.tsx:1: /);
    expect(got[0]).toMatch(/spaces-sdk\/data/);
  });

  it('names the line of the call', () => {
    expect(scan('const a = 1;\nconst b = 2;\nfetch(url);')[0]).toMatch(/:3: /);
  });

  it('a call inside a template expression is code and is refused', () => {
    expect(scan('const t = `${{ k: 1 }.k + fetch(u)}`;')).toHaveLength(1);
    expect(scan('const t = `a ${await fetch(u)} b`;')).toHaveLength(1);
  });

  it('refuses self.fetch', () => {
    expect(scan('self.fetch(a);')[0]).toContain('fetch is a direct network call');
  });

  it('reports each problem, in file order', () => {
    const got = scan("import a from 'x';\nfetch(u);\nnew WebSocket(u);");
    expect(got.map((p) => /:(\d+): /.exec(p)?.[1])).toEqual(['1', '2', '3']);
  });
});

describe('a name is not a call', () => {
  it.each([
    ['<Loader fetch={load} />'],
    ['function L({ fetch, id }: P) { return null; }'],
    ['const L = ({ fetch }) => fetch;'],
    ['interface P { id: string; fetch: () => void }'],
    ['interface P {\n  id: string;\n  fetch: () => void;\n}'],
    ['type P = {\n  id: string\n  fetch: () => void\n};'],
    ['const api = { fetch() { return 1; } };'],
    ['const api = { async fetch() { return 1; } };'],
    ['class K { fetch = 1 }'],
    ['class K {\n  fetch(): Promise<void> {\n    return Promise.resolve();\n  }\n}'],
    ['class K {\n  async fetch(id: string) { return id; }\n}'],
    ['interface P { id: string; fetch(id: string): void }'],
    ['abstract class A {\n  abstract fetch(): void;\n  readonly ready = 1;\n}'],
    ['export default function fetch(a: string): void {}'],
    ['const o = {\n  id: 1,\n  fetch: load,\n};'],
    ['const { fetch: f } = sdk;'],
    ['state.fetch(1); this.fetch(1); client?.fetch(1);'],
    ['const useFetch = 1; fetchItems(); const FETCH = 2;'],
    ['type S = { WebSocket: boolean; EventSource?: string };'],
    ['<Feed WebSocket={a} XMLHttpRequest={b} EventSource={c} />'],
    ['function f({ WebSocket, EventSource }) { return [WebSocket, EventSource]; }'],
    ['class K { WebSocket = 1; XMLHttpRequest() {} }'],
  ])('passes %s', (text) => {
    expect(scan(text)).toEqual([]);
  });

  it.each([
    ['fetch(url);'],
    ['const r = await fetch(url);'],
    ['x ? await fetch(a) : b;'],
    ['x\n  ? fetch(a)\n  : b;'],
    ['if (ok) fetch(a);'],
    ['foo(fetch(a));'],
    ['window.fetch(a);'],
    ['globalThis.fetch(a);'],
    ['self.fetch(a);'],
    ['const f = fetch;'],
    ['new WebSocket(a);'],
    ['new window.WebSocket(a);'],
    ['new XMLHttpRequest();'],
    ['new EventSource(a);'],
    ['navigator.sendBeacon(a, b);'],
    ['let s: WebSocket | null = null;'],
    ['if (x instanceof EventSource) {}'],
  ])('still refuses %s', (text) => {
    expect(scan(text)).toHaveLength(1);
  });
});

describe('a comment or quoted text that holds one of the words is not refused', () => {
  it.each([
    ['// fetch(url) is not allowed here'],
    ['/* new WebSocket(u) */ const a = 1;'],
    ['/**\n * Do not use fetch( or XMLHttpRequest.\n */\nconst a = 1;'],
    ["// import x from 'nope';"],
    ["/* import x from 'nope'; */"],
    ['const s = "fetch(url)";'],
    ["const s = 'new XMLHttpRequest()';"],
    ['const s = `navigator.sendBeacon(x)`;'],
    ['const s = `${a} fetch(x) ${b}`;'],
    ['const s = `${{ k: 1 }.k} fetch(x) ${`inner fetch(y)`}`;'],
    ['const s = "// not a comment fetch(x)"; const a = 1;'],
    ["const s = 'it\\'s fetch(x)';"],
    ['const re = /fetch\\(/; const a = 1;'],
    ['const re = /[/]fetch(/; const a = 1;'],
    ['const re = /[^/]+/g; const b = re.exec(`fetch(`);'],
    ['const a = b / 2; // fetch(x)'],
    ['const o = { fetch: 1, WebSocket: 2 }; o.EventSource;'],
  ])('passes %s', (text) => {
    expect(scan(text)).toEqual([]);
  });

  it('code after a comment on the next line is still scanned', () => {
    expect(scan('// note\nfetch(u);')).toHaveLength(1);
    expect(scan('/* a\n b */ fetch(u);')[0]).toMatch(/:2: /);
  });

  it('code after a string that holds a comment marker is still scanned', () => {
    expect(scan('const s = "//"; fetch(u);')).toHaveLength(1);
  });

  it('known limit: the scan cannot tell JSX text from code, so prose with a call word is refused', () => {
    expect(scan('const t = <p>Do not call fetch(url)</p>;')).toHaveLength(1);
  });

  it('an apostrophe in JSX text does not hide the next line', () => {
    expect(scan("const t = <p>Don't</p>;\nfetch(u);")).toHaveLength(1);
  });
});

describe('every script kind is scanned; other kinds are not', () => {
  const bad = "import x from '@/lib/api';\n";
  it.each([...SCRIPT_EXTENSIONS, ...SCRIPT_EXTENSIONS.map((e) => e.toUpperCase())])(
    'scans .%s',
    (ext) => {
      const got = customerFileProblems([`src/a.${ext}`], () => bad);
      expect(got).toHaveLength(1);
      expect(got[0]).toContain(`src/a.${ext}:1:`);
    }
  );

  it('does not read JSON, CSS or images as script', () => {
    const text = "import x from '@/lib/api'; fetch(u);";
    expect(customerFileProblems(['a.json', 'a.css', 'a.svg', 'a.png'], () => text)).toEqual([]);
  });

  it('scans nothing when no reader is given (the file-kind check alone)', () => {
    expect(customerFileProblems(['src/a.ts'])).toEqual([]);
  });
});

describe('the sync step', () => {
  let repo: string;
  let frontend: string;
  const MANIFEST = {
    id: 'mine',
    name: 'Mine',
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
  const REAL_SCHEMA = join(
    dirname(fileURLToPath(import.meta.url)),
    '../../../../../extensions/spaces/space-manifest.schema.json'
  );

  function addSpace(root: string, id: string, source: string) {
    const dir = join(root, id, '1.0.0');
    mkdirSync(join(dir, 'src'), { recursive: true });
    writeFileSync(join(dir, 'space-manifest.json'), JSON.stringify({ ...MANIFEST, id }));
    writeFileSync(join(dir, 'src', 'index.tsx'), source);
  }
  const files = (dir: string, base = dir): string[] =>
    readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
      e.isDirectory() ? files(join(dir, e.name), base) : [join(dir, e.name).slice(base.length + 1)]
    );

  beforeEach(() => {
    repo = mkdtempSync(join(tmpdir(), 'sync-scan-'));
    frontend = join(repo, 'frontend');
    mkdirSync(join(frontend, 'src'), { recursive: true });
    mkdirSync(join(repo, 'extensions', 'spaces'), { recursive: true });
    writeFileSync(
      join(repo, 'extensions', 'spaces', 'space-manifest.schema.json'),
      readFileSync(REAL_SCHEMA)
    );
    writeFileSync(join(repo, 'extensions', 'spaces', 'first-party.yaml'), 'first_party:\n  - fp\n');
  });
  afterEach(() => rmSync(repo, { recursive: true, force: true }));

  const BAD = "import x from '@/lib/api';\nexport default () => { fetch('/x'); return null; };\n";
  const sync = (customer?: string) =>
    syncSpaces({
      repoRoot: repo,
      frontendDir: frontend,
      customerRoots: customer ? [customer] : [],
    });

  it('fails a customer Space under extensions/spaces, naming file and line, and writes nothing', () => {
    addSpace(join(repo, 'extensions', 'spaces'), 'mine', BAD);
    let message = '';
    try {
      sync();
    } catch (e) {
      message = (e as Error).message;
    }
    expect(message).toMatch(/mine\/1\.0\.0\/src\/index\.tsx:1: .*'@\/lib\/api'/);
    expect(message).toMatch(/mine\/1\.0\.0\/src\/index\.tsx:2: .*fetch/);
    expect(() => readdirSync(join(frontend, 'src', 'spaces'))).toThrow();
  });

  it('fails a customer root the same way', () => {
    const customer = join(repo, 'customer');
    addSpace(customer, 'mine', BAD);
    expect(() => sync(customer)).toThrow(/customer\[0\]\/mine\/1\.0\.0\/src\/index\.tsx:1:/);
  });

  it('passes the same file in a first-party Space and copies it byte for byte', () => {
    addSpace(join(repo, 'extensions', 'spaces'), 'fp', BAD);
    expect(sync().spaces).toEqual(['fp']);
    expect(readFileSync(join(frontend, 'src', 'spaces', 'fp', 'src', 'index.tsx'), 'utf8')).toBe(
      BAD
    );
  });

  it('passes a customer Space of ordinary code and copies every file', () => {
    addSpace(
      join(repo, 'extensions', 'spaces'),
      'mine',
      "import { useT } from '@medialake/spaces-sdk/shell';\nimport React from 'react';\nimport './a.css';\nexport default () => null;\n"
    );
    expect(sync().spaces).toEqual(['mine']);
    expect(files(join(frontend, 'src', 'spaces', 'mine')).sort()).toEqual([
      'space-manifest.json',
      'src/index.tsx',
    ]);
  });
});
