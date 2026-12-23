/**
 * Runs the customer boundary scenarios in plain Node (esbuild does not run inside the jsdom
 * test environment) and prints one JSON document. The test file reads it.
 *
 * Per scenario: the real sync step copies a customer Space into a scratch project, the real
 * `eslint.config.js` lints the copy, and Vite resolves and builds it.
 */
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  realpathSync,
  readdirSync,
  rmSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { ESLint } from 'eslint';
import tsconfigPaths from 'vite-tsconfig-paths';
import { build, createServer } from 'vite';
import {
  NON_CODE_EXTENSIONS,
  SCRIPT_EXTENSIONS,
  syncSpaces,
} from '../../../../scripts/sync-spaces.mjs';
import { CASES, LEAK, MARKER } from './cases.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const FRONTEND = join(HERE, '../../../..');
const REPO = join(FRONTEND, '..');
const CONFIG = join(FRONTEND, 'eslint.config.js');
const ID = 'evil';

// The scratch folder may sit behind a symlink; the bundler reports real paths.
// PROBE_NESTED puts the project under a folder that holds /src/spaces/<x>/, as a checkout
// inside a build agent's workspace might sit.
const base = realpathSync(mkdtempSync(join(tmpdir(), 'spaces-e2e-')));
const root = process.env.PROBE_NESTED ? join(base, 'src', 'spaces', 'proj') : base;
mkdirSync(root, { recursive: true });
const only = process.env.PROBE_ONLY ? new Set(process.env.PROBE_ONLY.split(',')) : null;
const fe = join(root, 'frontend');
const spaceDir = () => join(fe, 'src', 'spaces', ID);
const sourceDir = () => join(root, 'extensions', 'spaces', ID, '1.0.0');

function put(base, rel, text) {
  const file = join(base, rel);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, text);
}

function makeProject() {
  put(fe, 'src/shared/api/index.ts', `export const api = '${MARKER}';\nglobalThis.__app = api;\n`);
  put(fe, 'src/index.css', 'body{margin:0}\n');
  put(
    fe,
    'tsconfig.json',
    JSON.stringify({ compilerOptions: { baseUrl: '.', paths: { '@/*': ['./src/*'] } } })
  );
  put(fe, 'src/sdk-stub.ts', 'export const Button = 1;\n');
  mkdirSync(join(root, 'extensions', 'spaces'), { recursive: true });
  for (const f of ['first-party.yaml', 'space-manifest.schema.json'])
    copyFileSync(join(REPO, 'extensions/spaces', f), join(root, 'extensions/spaces', f));
}

const manifest = (id) =>
  JSON.stringify({
    id,
    name: id,
    icon: 'Compass',
    description: 'd',
    version: '1.0.0',
    entry: 'src/index.tsx',
    scopes: [],
    handles: [],
    example: false,
    accent: 'teal',
    tagline: 't',
  });

function writeSpace(id, files, entryImports = []) {
  const base = join(root, 'extensions', 'spaces');
  for (const name of readdirSync(base))
    if (!/\.(yaml|json)$/.test(name)) rmSync(join(base, name), { recursive: true, force: true });
  const dir = join(base, id, '1.0.0');
  put(dir, 'space-manifest.json', manifest(id));
  put(dir, 'release.yaml', 'api_version: medialake.release/v1\n');
  const entry = `${entryImports.map((s, i) => `import * as m${i} from '${s}';`).join('\n')}\nexport default function S() { return [${entryImports.map((_, i) => `m${i}`).join(',')}]; }\n`;
  put(dir, 'src/index.tsx', entry);
  for (const [rel, text] of Object.entries(files)) put(dir, rel, text);
}

function sync(customerRoots = []) {
  rmSync(join(fe, 'src', 'spaces'), { recursive: true, force: true });
  try {
    syncSpaces({ repoRoot: root, frontendDir: fe, customerRoots });
    return null;
  } catch (e) {
    return e.message;
  }
}

const eslint = new ESLint({ cwd: fe, overrideConfigFile: CONFIG, errorOnUnmatchedPattern: false });

async function lintFindings(id = ID) {
  const results = await eslint.lintFiles([`src/spaces/${id}`]);
  return results.flatMap((r) =>
    r.messages
      .filter((m) => m.ruleId && /^(spaces\/|no-restricted-)/.test(m.ruleId))
      .map((m) => `${r.filePath.split('/spaces/')[1]}: ${m.ruleId}`)
  );
}

const viteBase = () => ({
  root: fe,
  configFile: false,
  logLevel: 'silent',
  plugins: [tsconfigPaths({ root: fe })],
  resolve: {
    alias: [
      { find: /^@medialake\/spaces-sdk\/.*$/, replacement: join(fe, 'src/sdk-stub.ts') },
      { find: '@', replacement: join(fe, 'src') },
    ],
  },
});

/** 'marker' (the bundle holds application code), 'clean', or 'failed' (the bundler stopped). */
async function bundle() {
  try {
    const out = await build({
      ...viteBase(),
      build: {
        write: false,
        minify: false,
        rollupOptions: {
          input: join(spaceDir(), 'src/index.tsx'),
          external: ['react', 'react/jsx-runtime'],
          preserveEntrySignatures: 'strict',
        },
      },
    });
    const outputs = (Array.isArray(out) ? out : [out]).flatMap((o) =>
      'output' in o ? o.output : []
    );
    const code = outputs.map((o) => ('code' in o ? o.code : String(o.source))).join('\n');
    if (process.env.PROBE_DEBUG) process.stderr.write(`--- bundle\n${code.slice(0, 600)}\n`);
    return code.includes(MARKER) ? 'marker' : 'clean';
  } catch {
    return 'failed';
  }
}

function copyTree(from, to) {
  for (const e of readdirSync(from, { withFileTypes: true })) {
    if (e.isDirectory()) copyTree(join(from, e.name), join(to, e.name));
    else {
      mkdirSync(to, { recursive: true });
      copyFileSync(join(from, e.name), join(to, e.name));
    }
  }
}

const server = () =>
  createServer({
    ...viteBase(),
    server: { middlewareMode: true, hmr: false, watch: null },
    appType: 'custom',
    optimizeDeps: { noDiscovery: true, include: [] },
  });

const out = {
  nestedRoot: root.includes('/src/spaces/proj'),
  cases: [],
  resolve: [],
  tie: {},
  firstParty: {},
  customerRoot: null,
  message: null,
};

try {
  makeProject();

  // 1. Every scenario.
  for (const c of CASES.filter((x) => !only || only.has(x.file))) {
    writeSpace(ID, { [c.file]: c.content ?? LEAK, ...(c.extra ?? {}) }, [
      c.spec.startsWith('./src/') ? c.spec.replace('./src/', './') : c.spec,
    ]);
    const r = {
      file: c.file,
      refusal: sync(),
      written: false,
      findings: [],
      bundle: null,
      leakBundle: null,
    };
    r.written = existsSync(spaceDir());
    if (r.refusal === null) {
      r.findings = await lintFindings();
      r.bundle = await bundle();
    } else if (c.leaks) {
      // The attack is real: build the same Space with the file let through.
      rmSync(join(fe, 'src', 'spaces'), { recursive: true, force: true });
      copyTree(sourceDir(), spaceDir());
      r.leakBundle = await bundle();
      // The import scan in the sync step and the lint rule are two layers: lint the copy the
      // sync step refused, so the lint rule is still shown to hold on its own.
      r.findings = await lintFindings();
    }
    out.cases.push(r);
  }

  // 2. Folder and kind imports through the bundler's own resolver.
  writeSpace(
    ID,
    {
      'src/dir/index.ts': 'export const d = 1;\n',
      'src/dir/deep/index.js': 'export const e = 1;\n',
      'src/mod.ts': 'export const m = 1;\n',
      'src/data.json': '{"a":1}',
      'src/s.css': '.a{color:red}\n',
      'src/i.png': 'png',
      'src/i.svg': '<svg/>',
    },
    ['./dir']
  );
  out.resolveSync = sync();
  {
    const s = await server();
    const importer = join(spaceDir(), 'src/index.tsx');
    for (const spec of [
      './dir',
      './dir/',
      './dir/deep',
      './mod',
      './data.json',
      './s.css',
      './i.png',
      './i.svg',
      './dir/../mod',
      './nothing',
      './dir/package.json',
      '../../shared/api',
    ]) {
      const r = await s.pluginContainer.resolveId(spec, importer);
      out.resolve.push({
        spec,
        id: r?.id ?? null,
        inside: !!r && r.id.startsWith(spaceDir() + '/'),
      });
    }
    await s.close();
  }

  // 3. The two lists against the lint config and the bundler.
  {
    const caseVariants = (w) =>
      [...w].reduce(
        (all, ch) => all.flatMap((h) => [...new Set([h + ch.toLowerCase(), h + ch.toUpperCase()])]),
        ['']
      );
    out.tie.scriptNotLinted = [];
    for (const ext of SCRIPT_EXTENSIONS.flatMap(caseVariants)) {
      const cfg = await eslint.calculateConfigForFile(`src/spaces/zz/src/a.${ext}`);
      const sev = cfg?.rules?.['spaces/sdk-only'];
      if (!(sev === 2 || (Array.isArray(sev) && sev[0] === 2))) out.tie.scriptNotLinted.push(ext);
    }
    const first = await eslint.calculateConfigForFile('src/spaces/starter/src/a.ts');
    out.tie.firstPartyRule = first?.rules?.['spaces/sdk-only'] ?? null;

    writeSpace(ID, {}, []);
    const s = await server();
    out.tie.nonCodeRan = [];
    for (const ext of NON_CODE_EXTENSIONS) {
      for (const e of [ext]) {
        put(sourceDir(), `src/probe.${e}`, LEAK);
        sync();
        let code = '';
        try {
          code = (await s.transformRequest(`/src/spaces/${ID}/src/probe.${e}`))?.code ?? '';
        } catch {
          code = '';
        }
        if (code.includes('/src/shared/api')) out.tie.nonCodeRan.push(e);
      }
    }
    // Markdown: the bundler reads it as script, which is why it is not on the list.
    rmSync(join(sourceDir(), 'src'), { recursive: true, force: true });
    put(sourceDir(), 'src/index.tsx', 'export default () => null;\n');
    put(sourceDir(), 'src/probe.md', LEAK);
    out.tie.mdSyncMessage = sync();
    put(spaceDir(), 'src/probe.md', LEAK);
    try {
      out.tie.mdRan = (
        (await s.transformRequest(`/src/spaces/${ID}/src/probe.md`))?.code ?? ''
      ).includes('/src/shared/api');
    } catch {
      out.tie.mdRan = false;
    }
    await s.close();
  }

  // 4. First-party Spaces keep today's behaviour; a customer root is checked; the message.
  writeSpace('starter', {
    'src/odd.foo': 'x',
    'src/noext': 'x',
    'tsconfig.json': '{}',
    'src/pkg/package.json': '{}',
  });
  out.firstParty.refusal = sync();
  out.firstParty.noextWritten = existsSync(join(fe, 'src/spaces/starter/src/noext'));

  const customerRoot = join(root, 'customer-root');
  put(customerRoot, `${ID}/1.0.0/space-manifest.json`, manifest(ID));
  put(customerRoot, `${ID}/1.0.0/src/index.tsx`, 'export default () => null;\n');
  put(customerRoot, `${ID}/1.0.0/src/noext`, 'x');
  rmSync(join(root, 'extensions', 'spaces', 'starter'), { recursive: true, force: true });
  try {
    syncSpaces({ repoRoot: root, frontendDir: fe, customerRoots: [customerRoot] });
  } catch (e) {
    out.customerRoot = e.message;
  }

  writeSpace(ID, { 'src/a.foo': 'x', 'PACKAGE.JSON': '{}', 'src/b.md': 'x' });
  out.message = sync();
} finally {
  rmSync(base, { recursive: true, force: true });
}
process.stdout.write(`\n@@RESULT@@${JSON.stringify(out)}\n`);
