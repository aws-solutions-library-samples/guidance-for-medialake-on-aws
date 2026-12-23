/**
 * The scenarios of the customer boundary test: one file a customer Space can carry, what its
 * entry imports, and which control must stop it ("sync", "lint") or why it is harmless
 * ("inside"). Plain data, shared by the probe script and the test.
 */
export const MARKER = 'APP_MARKER_API_CLIENT';
export const LEAK = "import { api } from '@/shared/api';\nexport const x = api;\n";

const pkgEscape = (up) =>
  JSON.stringify({ name: 'p', main: `${'../'.repeat(up)}shared/api/index.ts` });

export const CASES = [
  // Script kinds that import the application: refused by the sync step's import scan and by the lint rule.
  ...['ts', 'tsx', 'js', 'jsx', 'mjs', 'cjs', 'mts', 'cts', 'TS', 'Tsx', 'JS', 'cJs'].map(
    (ext) => ({ file: `src/x.${ext}`, spec: `./x.${ext}`, by: 'scan', leaks: true })
  ),
  { file: 'src/x.test.tsx', spec: './x.test.tsx', by: 'scan', leaks: true },
  { file: 'src/__tests__/t.ts', spec: './__tests__/t', by: 'scan', leaks: true },
  { file: 'src/vite.config.ts', spec: './vite.config', by: 'scan', leaks: true },
  { file: 'src/x.json.js', spec: './x.json.js', by: 'scan', leaks: true },
  // A folder named like a file, imported as a folder: its index is linted.
  { file: 'src/x.ts/index.ts', spec: './x.ts', by: 'scan', leaks: true },
  // Reaching the application with a plain relative path.
  {
    file: 'src/up.ts',
    spec: './up',
    content: "export * from '../../../shared/api';\n",
    by: 'scan',
    leaks: true,
  },
  // Extensionless import of a script file.
  { file: 'src/y.ts', spec: './y', by: 'scan', leaks: true },
  // Unknown kinds the bundler would read as script (B2): the sync step refuses them.
  ...[
    'noext',
    'x.foo',
    'x.ts.bak',
    'x.mdx',
    'x.vue',
    'x.svelte',
    'x.html',
    'x.wasm',
    'x.map',
    'x.yaml',
    'x.yml',
    'x.md',
    'x.txt',
    'x.TXT',
    'x.ts.',
    'x.ts ',
    'x.tѕ', // Cyrillic s
    'x.ｔs', // full-width t
    'x.jsx.d',
    '.hidden.ts',
  ].map((name) => ({ file: `src/${name}`, spec: `./${name}`, by: 'sync' })),
  { file: 'src/empty', spec: './empty', content: '', by: 'sync' },
  // Non-code kinds in capitals: the bundler reads them as script, so the sync step refuses them.
  ...['JSON', 'CSS', 'Json'].map((ext) => ({
    file: `src/data.${ext}`,
    spec: `./data.${ext}`,
    by: 'sync',
    leaks: true,
  })),
  ...['SVG', 'PNG'].map((ext) => ({ file: `src/data.${ext}`, spec: `./data.${ext}`, by: 'sync' })),
  // Tool configuration files (B1): the sync step refuses them, whatever their case.
  {
    file: 'src/pkg/package.json',
    spec: './pkg',
    content: pkgEscape(4),
    by: 'sync',
    leaks: true,
  },
  { file: 'src/pkg2/PACKAGE.JSON', spec: './pkg2', content: pkgEscape(4), by: 'sync' },
  { file: 'src/pkg3/Package.Json', spec: './pkg3', content: pkgEscape(4), by: 'sync' },
  {
    file: 'src/node_modules/pkg/package.json',
    spec: './node_modules/pkg',
    content: pkgEscape(5),
    by: 'sync',
    leaks: true,
  },
  {
    file: 'tsconfig.json',
    spec: './ok',
    content: '{"compilerOptions":{"jsx":"react-jsx","jsxImportSource":"../../shared"}}',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  {
    file: 'src/tsconfig.app.json',
    spec: './ok',
    content: '{}',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  {
    file: 'jsconfig.json',
    spec: './src/ok',
    content: '{}',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  {
    file: 'postcss.config.js',
    spec: './src/ok',
    content: 'export default {};\n',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  {
    file: '.postcssrc.json',
    spec: './src/ok',
    content: '{"plugins":{"../../../x":{}}}',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  {
    file: '.npmrc',
    spec: './src/ok',
    content: 'x=1\n',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  {
    file: '.babelrc',
    spec: './src/ok',
    content: '{}',
    extra: { 'src/ok.ts': 'export const ok = 1;\n' },
    by: 'sync',
  },
  // A stylesheet that loads a script at build time.
  {
    file: 'src/p.css',
    spec: './p.css',
    content: '@plugin "../../../shared/api/index.ts";\n',
    by: 'sync',
  },
  {
    file: 'src/c.css',
    spec: './c.css',
    content: '@config "../../../shared/api/index.ts";\n',
    by: 'sync',
  },
  // A worker started from a file whose name switches other rules off (the lint refuses it).
  ...['main.tsx', 'logger.ts', 'x.stories.tsx'].map((name) => ({
    file: `src/${name}`,
    spec: `./${name}`,
    content:
      "export const w = new Worker(new URL('../../../shared/api/index.ts', import.meta.url), { type: 'module' });\n",
    by: 'lint',
    leaks: true,
  })),
  // CSS directives written with escapes.
  ...['@\\70lugin', '@\\000070lugin', '@\\70 lugin', '@pl\\ugin', '@\\63onfig', '@PLUGIN'].map(
    (d, i) => ({
      file: `src/e${i}.css`,
      spec: `./e${i}.css`,
      content: `${d} "../../../shared/api/index.ts";\n`,
      by: 'sync',
    })
  ),
  // Kinds that stay inside the folder or are not script.
  { file: 'src/dir/index.ts', spec: './dir', content: 'export const d = 1;\n', by: 'inside' },
  { file: 'src/dir2/index.js', spec: './dir2', content: 'export const d = 1;\n', by: 'inside' },
  { file: 'src/data.json', spec: './data.json', content: '{"a":1}', by: 'inside' },
  {
    file: 'src/s.css',
    spec: './s.css',
    content: '.a{color:red}\n',
    by: 'inside',
  },
  { file: 'src/i.png', spec: './i.png', content: LEAK, by: 'inside' },
  { file: 'src/i.svg', spec: './i.svg', content: LEAK, by: 'inside' },
  { file: 'src/i.ico', spec: './i.ico', content: LEAK, by: 'inside' },
  { file: 'src/empty.ts', spec: './empty', content: '', by: 'inside' },
];
