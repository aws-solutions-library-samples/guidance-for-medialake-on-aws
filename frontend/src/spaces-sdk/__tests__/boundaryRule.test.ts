/**
 * The Spaces boundary lint rule, run through the repository's own ESLint config on virtual
 * files: a customer Space may import only the five SDK entry points, `react` and its own
 * folder; the same import in a first-party Space passes.
 */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { ESLint } from 'eslint';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { readFirstParty } from '../../../scripts/sync-spaces.mjs';
import { FRONTEND_DIR } from './sdkSurface';

const eslint = new ESLint({ cwd: FRONTEND_DIR });
const REPO = join(FRONTEND_DIR, '..');

const BOUNDARY = [
  'spaces/sdk-only',
  'no-restricted-globals',
  'no-restricted-properties',
  'no-restricted-syntax',
];

async function violations(filePath: string, code: string): Promise<string[]> {
  const [result] = await eslint.lintText(code, { filePath: join(FRONTEND_DIR, filePath) });
  return result.messages
    .filter((m) => m.ruleId && BOUNDARY.includes(m.ruleId))
    .map((m) => `${m.ruleId}: ${m.message}`);
}

const CUSTOMER = 'src/spaces/acme-tools/src/index.tsx';
const FIRST_PARTY = 'src/spaces/library/src/index.tsx';

describe('Spaces boundary rule', () => {
  beforeAll(() => {
    // Warm the config once; the first lint loads every plugin.
  }, 60_000);

  it.each([
    ["import { Button } from '@medialake/spaces-sdk/ui';"],
    ["import { Grid } from '@medialake/spaces-sdk/media';"],
    ["import { api } from '@medialake/spaces-sdk/data';"],
    ["import { useSpace } from '@medialake/spaces-sdk/shell';"],
    ["import { ChatPanel } from '@medialake/spaces-sdk/agents';"],
    ["import { useState } from 'react';"],
    ["import { jsx } from 'react/jsx-runtime';"],
    ["import Panel from './components/Panel';"],
    ["import data from './data/items.json';"],
    ["export { thing } from './components/thing';"],
    ["const Lazy = () => import('./Lazy');"],
    ["import type { SpaceContextValue } from '@medialake/spaces-sdk/shell';"],
  ])(
    'lets a customer Space write %s',
    async (code) => {
      expect(await violations(CUSTOMER, code)).toEqual([]);
    },
    60_000
  );

  it.each([
    ["import { Button } from '@/shared/components/ui/primitives';", 'application module'],
    ["import { Button } from '@/config/design-system';", 'design system'],
    ["import { api } from '@/shared/api';", 'api internals'],
    ["import type { Asset } from '@/features/assets/types';", 'type import'],
    ["import { x } from '../../library/src/index';", 'another Space'],
    ["import { x } from '../../../features/chat';", 'climbs out of the folder'],
    ["import { x } from '../../../../src/features/chat';", 'climbs out and back in'],
    ["import { x } from '@medialake/spaces-sdk/timeline';", 'not an entry point'],
    ["import { x } from '@medialake/spaces-sdk/ui/Button';", 'a file below an entry point'],
    ["import { x } from '@medialake/spaces-sdk';", 'the bare SDK name'],
    ["import { x } from 'lodash';", 'another package'],
    ["import { x } from 'react-dom';", 'react-dom'],
    ["import { x } from 'node:fs';", 'node built-in'],
    ["import { x } from '/src/features/chat';", 'absolute path'],
    ["export * from '@/features/chat';", 'export star'],
    ["export { x } from '@/features/chat';", 'export from'],
    ["const m = import('@/features/chat');", 'dynamic import'],
    ['const name = "x"; const m = import(name);', 'computed dynamic import'],
    ["const m = require('@/features/chat');", 'require'],
    ["const all = import.meta.glob('/src/**/*.ts');", 'import.meta.glob'],
    ["type T = import('@/features/chat').X;", 'import type expression'],
  ])(
    'stops a customer Space writing %s (%s)',
    async (code) => {
      expect((await violations(CUSTOMER, code)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it.each([
    'fetch("/v1/assets");',
    'new XMLHttpRequest();',
    'new WebSocket("wss://example.invalid");',
    'new EventSource("/stream");',
    'window.fetch("/v1/assets");',
    'globalThis.fetch("/v1/assets");',
    'navigator.sendBeacon("/v1/log", "x");',
  ])(
    'stops a customer Space making its own network call: %s',
    async (code) => {
      expect((await violations(CUSTOMER, code)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it.each([
    ["// eslint-disable-next-line spaces/sdk-only\nimport { api } from '@/shared/api';"],
    ["/* eslint-disable */\nimport { api } from '@/shared/api';"],
    ["new Worker(new URL('../../../features/chat/x.ts', import.meta.url));"],
    ["new SharedWorker('/x.js');"],
  ])(
    'stops a customer Space getting round the rule: %s',
    async (code) => {
      expect((await violations(CUSTOMER, code)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it('lets a first-party Space import application modules', async () => {
    const code = "import { Button } from '@/shared/components/ui/primitives';\nfetch('/x');";
    expect(await violations(FIRST_PARTY, code)).toEqual([]);
    expect(await violations('src/spaces/agents/src/index.tsx', code)).toEqual([]);
  }, 60_000);

  it('does not apply to application code or to the SDK itself', async () => {
    const code = "import { Button } from '@/shared/components/ui/primitives';";
    expect(await violations('src/features/chat/Thing.tsx', code)).toEqual([]);
    expect(await violations('src/spaces-sdk/ui/index.ts', code)).toEqual([]);
  }, 60_000);

  it('applies to a customer Space test file too: the bundler loads it like any other', async () => {
    const code = "import { x } from '@/features/chat';";
    expect(
      (await violations('src/spaces/acme-tools/src/__tests__/a.test.tsx', code)).length
    ).toBeGreaterThan(0);
  }, 60_000);
});

/** The starter Space shown to authors must obey the customer rule, though it is first-party. */
describe('the starter Space under the customer rule', () => {
  const STARTER = join(REPO, 'extensions/spaces/starter');

  function sourceFiles(dir: string): string[] {
    return readdirSync(dir).flatMap((name) => {
      const full = join(dir, name);
      if (statSync(full).isDirectory()) return sourceFiles(full);
      return /\.(ts|tsx)$/.test(name) ? [full] : [];
    });
  }

  it('imports only the five entry points, react and its own folder', async () => {
    expect(existsSync(STARTER), 'extensions/spaces/starter exists').toBe(true);
    const versionDir = join(
      STARTER,
      readdirSync(STARTER)
        .filter((n) => /^\d/.test(n))
        .sort()
        .pop()!
    );
    const files = sourceFiles(versionDir);
    expect(files.length).toBeGreaterThan(0);
    for (const file of files) {
      // Pretend the file sits in a customer Space of the same layout.
      const virtual = `src/spaces/starter-as-customer/${relative(versionDir, file)}`;
      expect(await violations(virtual, readFileSync(file, 'utf8')), file).toEqual([]);
    }
  }, 120_000);
});

const APP_IMPORT = "import { api } from '@/shared/api';\nexport default api;\n";

/**
 * The sync step copies every file of a Space folder, whatever its name, and the bundler loads
 * any of the script kinds below by a relative import. Each one has to meet the customer rule.
 */
describe('every file the sync step copies meets the customer rule', () => {
  it.each(['ts', 'tsx', 'mts', 'cts', 'js', 'jsx', 'mjs', 'cjs'])(
    'a customer .%s file importing application code is refused',
    async (ext) => {
      expect(
        (await violations(`src/spaces/acme-tools/src/x.${ext}`, APP_IMPORT)).length
      ).toBeGreaterThan(0);
    },
    60_000
  );

  it.each([
    'src/spaces/acme-tools/src/x.JS',
    'src/spaces/acme-tools/src/x.Tsx',
    'src/spaces/acme-tools/src/x.MJS',
    'src/spaces/acme-tools/src/x.cJs',
    'src/spaces/acme-tools/src/x.JSX',
    'src/spaces/acme-tools/src/x.test.tsx',
    'src/spaces/acme-tools/src/x.spec.ts',
    'src/spaces/acme-tools/src/x.test.js',
    'src/spaces/acme-tools/src/__tests__/t.tsx',
    'src/spaces/acme-tools/src/__tests__/t.js',
    'src/spaces/acme-tools/src/__mocks__/m.ts',
    'src/spaces/acme-tools/src/.hidden/x.ts',
    'src/spaces/acme-tools/src/.hidden.tsx',
    'src/spaces/acme-tools/src/x.d.ts',
    'src/spaces/acme-tools/src/x.stories.tsx',
    'src/spaces/acme-tools/node_modules/pkg/index.js',
    'src/spaces/acme-tools/src/node_modules/pkg/index.js',
    'src/spaces/acme-tools/dist/x.js',
    'src/spaces/acme-tools/dist/x.ts',
    'src/spaces/acme-tools/node_modules/pkg/index.ts',
    'src/spaces/acme-tools/src/node_modules/pkg/index.mjs',
    'src/spaces/acme-tools/.git/x.js',
    'src/spaces/acme-tools/coverage/x.js',
    'src/spaces/acme-tools/storybook-static/x.js',
    'src/spaces/acme-tools/cdk.out/x.js',
    'src/spaces/acme-tools/.tanstack/x.ts',
  ])(
    'a customer file at %s is refused',
    async (path) => {
      expect((await violations(path, APP_IMPORT)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it('a first-party Space may keep application imports in its tests and scripts', async () => {
    for (const path of [
      'src/spaces/agents/src/x.js',
      'src/spaces/agents/src/x.test.tsx',
      'src/spaces/agents/src/__tests__/t.tsx',
    ])
      expect(await violations(path, APP_IMPORT), path).toEqual([]);
  }, 60_000);

  it('a Space may not import a sibling Space whose id starts with its own', async () => {
    // `a` is a prefix of `agents`: a path check by prefix would let this through.
    expect(
      (await violations('src/spaces/a/src/index.tsx', "import x from '../../agents/src/x';")).length
    ).toBeGreaterThan(0);
    expect(
      (await violations('src/spaces/evil/src/index.tsx', "import x from '../../evil2/src/x';"))
        .length
    ).toBeGreaterThan(0);
  }, 60_000);
});

describe('one reader of first-party.yaml', () => {
  const read = (text: string) => {
    const dir = mkdtempSync(join(tmpdir(), 'fp-'));
    try {
      writeFileSync(join(dir, 'first-party.yaml'), text);
      return [...readFirstParty(join(dir, 'first-party.yaml')).ids].sort();
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  };

  it('reads the list under first_party only: a list under another key is not first-party', () => {
    expect(read('first_party:\n  - agents\n  - console\nother_key:\n  - evil\n')).toEqual([
      'agents',
      'console',
    ]);
    expect(read('other_key:\n  - evil\nfirst_party:\n  - agents\n')).toEqual(['agents']);
  });

  it('does not take an unindented line or a list before the key', () => {
    expect(read('other:\n  - evil\nfirst_party:\n  - agents\n- evil2\n')).toEqual(['agents']);
  });

  it('the lint config uses that reader and has no parser of its own', () => {
    const config = readFileSync(join(FRONTEND_DIR, 'eslint.config.js'), 'utf8');
    expect(config).toContain("from './scripts/sync-spaces.mjs'");
    expect(config).not.toMatch(/matchAll\(/);
  });
});

describe('workers and new URL(..., import.meta.url) in a customer Space', () => {
  const WORKER =
    "export const w = new Worker(new URL('../../../shared/api/index.ts', import.meta.url), { type: 'module' });";
  // A worker of a file inside the folder: only the worker ban refuses it, so the test sees a
  // config block that switches that ban off.
  const WORKER_INSIDE =
    "export const w = new Worker(new URL('./w.ts', import.meta.url), { type: 'module' });";
  // Later config blocks switch rules off for files by name (main.tsx, stories, logger.ts,
  // tests, index files). None may reach a customer Space.
  it.each([
    'src/spaces/acme-tools/src/main.tsx',
    'src/spaces/acme-tools/src/main.ts',
    'src/spaces/acme-tools/src/x.stories.tsx',
    'src/spaces/acme-tools/src/x.stories.ts',
    'src/spaces/acme-tools/src/logger.ts',
    'src/spaces/acme-tools/src/__tests__/w.ts',
    'src/spaces/acme-tools/src/x.test.ts',
    'src/spaces/acme-tools/src/index.ts',
    'src/spaces/acme-tools/src/x/index.tsx',
    'src/spaces/acme-tools/src/x/FooContext.tsx',
    'src/spaces/acme-tools/src/widgets/a.tsx',
  ])(
    'the worker ban holds in %s',
    async (path) => {
      expect((await violations(path, WORKER)).length).toBeGreaterThan(0);
      expect((await violations(path, WORKER_INSIDE)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it.each([
    ["export const a = new URL('../../../shared/api/index.ts', import.meta.url).href;", true],
    ["export const a = new URL('../../other/src/x.ts', import.meta.url).href;", true],
    ['const p = "x"; export const a = new URL(p, import.meta.url).href;', true],
    ['export const a = new URL(`./${name}.png`, import.meta.url).href;', true],
    ["export const a = new URL('./x.png', import.meta.url).href;", false],
    ["export const a = new URL('./sub/../x.png', import.meta.url).href;", false],
    ["export const a = new URL('https://example.com/x', import.meta.url).href;", false],
    ["export const a = new URL('../src/x.png', import.meta.url).href;", false],
  ])(
    '%s refused: %s',
    async (code, refused) => {
      const found = (await violations(CUSTOMER, code)).length > 0;
      expect(found).toBe(refused);
    },
    60_000
  );

  it('a first-party Space may start a worker', async () => {
    expect(await violations('src/spaces/agents/src/main.tsx', WORKER)).toEqual([]);
  }, 60_000);
});

describe('import.meta and JSX pragmas in a customer Space', () => {
  it.each([
    ["const g = import.meta['glob']('/src/**/*.ts');", 'computed key'],
    ["const k = 'glob'; const g = import.meta[k]('/src/**/*.ts');", 'computed variable'],
    ["const m = import.meta; const g = m.glob('/src/**/*.ts');", 'alias'],
    ["const { glob } = import.meta; glob('/src/**/*.ts');", 'destructuring'],
    ['export default [import.meta];', 'in an array'],
    ['use(import.meta);', 'as an argument'],
    ["const g = import.meta.glob('/src/**/*.ts');", 'direct glob'],
    ["const g = import.meta.globEager('/src/**/*.ts');", 'direct globEager'],
    ["const g = import.meta?.glob('/src/**/*.ts');", 'optional chain'],
    ['export const a = (0, import.meta).glob;', 'sequence expression'],
  ])(
    'refuses %s (%s)',
    async (code) => {
      expect((await violations(CUSTOMER, code)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it.each([
    ["export const u = new URL('./x.png', import.meta.url).href;"],
    ['export const e = import.meta.env.MODE;'],
    ['export const h = import.meta.hot;'],
  ])(
    'lets a customer Space read %s',
    async (code) => {
      expect(await violations(CUSTOMER, code)).toEqual([]);
    },
    60_000
  );

  it.each([
    ['/** @jsxImportSource ../../../shared */\nexport default () => <div />;'],
    ['/* @jsxRuntime classic */\nexport default () => <div />;'],
    ['/** @jsx h */\nexport default () => <div />;'],
    ['// @jsxFrag Frag\nexport default () => <></>;'],
    ['/**\n * Notes.\n * @jsxImportSource @/shared\n */\nexport const x = 1;'],
  ])(
    'refuses the pragma in %s',
    async (code) => {
      expect((await violations(CUSTOMER, code)).length).toBeGreaterThan(0);
    },
    60_000
  );

  it('does not refuse a comment that only looks similar', async () => {
    expect(
      await violations(CUSTOMER, '// jsx is fine here, @jsxy too\nexport const x = 1;')
    ).toEqual([]);
  }, 60_000);

  it('a first-party Space may use all of them', async () => {
    expect(
      await violations(
        FIRST_PARTY,
        "/** @jsxImportSource react */\nexport const g = import.meta['glob'];"
      )
    ).toEqual([]);
  }, 60_000);

  it('the starter and the guide need none of the refused forms', () => {
    const starter = join(REPO, 'extensions/spaces/starter/1.0.0/src');
    const walkText = (dir: string): string =>
      readdirSync(dir, { withFileTypes: true })
        .map((e) =>
          e.isDirectory() ? walkText(join(dir, e.name)) : readFileSync(join(dir, e.name), 'utf8')
        )
        .join('\n');
    expect(walkText(starter)).not.toMatch(/import\.meta|@jsx/);
  });
});

describe('a customer id that begins like a first-party id is not exempt', () => {
  it.each(['agentsx', 'xagents', 'agent', 'starter-2', 'starte', 'a', 'console2', 'librar'])(
    'id %s',
    async (id) => {
      expect(
        (await violations(`src/spaces/${id}/src/index.tsx`, APP_IMPORT)).length
      ).toBeGreaterThan(0);
    },
    60_000
  );
});

describe('the first-party reader fails closed', () => {
  const read = (text: string) => {
    const dir = mkdtempSync(join(tmpdir(), 'fp-'));
    try {
      writeFileSync(join(dir, 'first-party.yaml'), text);
      return [...readFirstParty(join(dir, 'first-party.yaml')).ids].sort();
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  };

  it.each([
    ['a second document', 'first_party:\n  - agents\n---\nfirst_party:\n  - evil\n'],
    ['a document marker before another key', 'first_party:\n  - agents\n---\nother: x\n'],
    ['a document end marker', 'first_party:\n  - agents\n...\nfirst_party:\n  - evil\n'],
    ['a repeated key', 'first_party:\n  - agents\nfirst_party:\n  - evil\n'],
    ['an item nested under an item', 'first_party:\n  - agents\n    - evil\n'],
    ['an item shifted under the first', 'first_party:\n  - agents\n   - evil\n'],
    ['a list inside an item', 'first_party:\n  - - evil\n'],
    ['a key inside an item', 'first_party:\n  - agents: evil\n'],
  ])('refuses %s with an error, and adds no id', (_label, text) => {
    expect(() => read(text)).toThrow(/first-party\.yaml:\d+: /);
  });

  it('still reads the real shapes', () => {
    expect(read('# c\nfirst_party:\n  - agents # x\n\n  - console\nother:\n  - evil\n')).toEqual([
      'agents',
      'console',
    ]);
    expect(read('first_party:\n\t- agents\n\t- console\n')).toEqual(['agents', 'console']);
  });

  it('an unindented item ends the list', () => {
    expect(read('first_party:\n  - agents\n- evil\n  - evil2\n')).toEqual(['agents']);
  });
});

describe('import x = require() in a customer Space', () => {
  it.each([
    ["import x = require('@/shared/api');", true],
    ["import x = require('../../../shared/api');", true],
    ["import x = require('lodash');", true],
    ["import x = require('../../other/src/x');", true],
    ["import x = require('./inside');", false],
    ["import x = require('react');", false],
    ["import x = require('@medialake/spaces-sdk/ui');", false],
  ])(
    '%s refused: %s',
    async (code, refused) => {
      expect((await violations(CUSTOMER, code)).length > 0).toBe(refused);
    },
    60_000
  );
});

/**
 * The Space folder comes from the project root (the lint run's cwd) plus `src/spaces/<id>`,
 * never from the first `/src/spaces/<x>/` in the absolute path: a checkout may itself sit
 * under such a folder.
 */
describe('the Space folder is worked out from the project root', () => {
  let outer: string;
  let nested: string;
  let nestedLint: ESLint;
  const SPACE = (id: string) => join(nested, 'src', 'spaces', id);
  const lintAt = async (file: string, code: string) => {
    const [result] = await nestedLint.lintText(code, { filePath: file });
    return result.messages
      .filter((m) => m.ruleId && BOUNDARY.includes(m.ruleId))
      .map((m) => `${m.ruleId}: ${m.message}`);
  };

  beforeAll(() => {
    outer = mkdtempSync(join(tmpdir(), 'root-'));
    nested = join(outer, 'src', 'spaces', 'proj', 'frontend');
    mkdirSync(nested, { recursive: true });
    nestedLint = new ESLint({
      cwd: nested,
      overrideConfigFile: join(FRONTEND_DIR, 'eslint.config.js'),
    });
  });
  afterAll(() => rmSync(outer, { recursive: true, force: true }));

  it('dir15: an import out of a customer Space is refused under a checkout path with /src/spaces/', async () => {
    const found = await lintAt(
      join(SPACE('evil'), 'src/index.tsx'),
      "import '../../../shared/api';"
    );
    expect(found.length).toBeGreaterThan(0);
  }, 60_000);

  it('the same line at a normal path is refused too', async () => {
    expect(
      (await violations('src/spaces/evil/src/index.tsx', "import '../../../shared/api';")).length
    ).toBeGreaterThan(0);
  }, 60_000);

  it('an import inside the folder is still allowed under that path', async () => {
    expect(await lintAt(join(SPACE('evil'), 'src/index.tsx'), "import './inside';")).toEqual([]);
  }, 60_000);

  it('a Space whose id equals the outer folder name is checked from the root', async () => {
    const file = join(SPACE('proj'), 'src/index.tsx');
    expect((await lintAt(file, "import '../../../shared/api';")).length).toBeGreaterThan(0);
    expect(
      (await lintAt(file, "import '../../../../frontend/src/shared/api';")).length
    ).toBeGreaterThan(0);
    expect(await lintAt(file, "import './inside';")).toEqual([]);
  }, 60_000);

  it('a first-party Space under such a path is not linted by the customer rule', async () => {
    expect(
      await lintAt(join(SPACE('agents'), 'src/index.tsx'), "import '../../../shared/api';")
    ).toEqual([]);
  }, 60_000);

  it('a file at the Space root is held to the Space folder', async () => {
    const file = join(SPACE('evil'), 'x.ts');
    expect((await lintAt(file, "import '../evil2/y';")).length).toBeGreaterThan(0);
    expect((await lintAt(file, "import '../../shared/api';")).length).toBeGreaterThan(0);
    expect(await lintAt(file, "import './y';")).toEqual([]);
  }, 60_000);

  it('a file outside src/spaces of the project is not a Space file', async () => {
    expect(await lintAt(join(nested, 'src/features/x.ts'), "import '../shared/api';")).toEqual([]);
  }, 60_000);
});
