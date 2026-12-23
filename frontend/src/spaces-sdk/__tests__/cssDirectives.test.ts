/**
 * A customer Space's stylesheet may not load a script at build time (`@plugin`, `@config`),
 * however the directive is spelled. Tailwind removes comments before it reads an at-rule
 * name, so `@plu/**\/gin` is a real `@plugin`; the sync step has to see it the same way.
 * These go through the real `syncSpaces`.
 */
import { copyFileSync, mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { syncSpaces } from '../../../scripts/sync-spaces.mjs';
import { FRONTEND_DIR } from './sdkSurface';

const REPO = join(FRONTEND_DIR, '..');
let root: string;
let fe: string;

const put = (rel: string, text: string) => {
  const file = join(root, rel);
  mkdirSync(dirname(file), { recursive: true });
  writeFileSync(file, text);
};

beforeAll(() => {
  root = realpathSync(mkdtempSync(join(tmpdir(), 'css-directives-')));
  fe = join(root, 'frontend');
  mkdirSync(join(fe, 'src'), { recursive: true });
  mkdirSync(join(root, 'extensions/spaces'), { recursive: true });
  for (const f of ['first-party.yaml', 'space-manifest.schema.json'])
    copyFileSync(join(REPO, 'extensions/spaces', f), join(root, 'extensions/spaces', f));
});
afterAll(() => rmSync(root, { recursive: true, force: true }));

/** Syncs a customer Space with these files; returns the error message, or null when accepted. */
function syncWith(files: Record<string, string>): string | null {
  rmSync(join(root, 'extensions/spaces/evil'), { recursive: true, force: true });
  const base = 'extensions/spaces/evil/1.0.0';
  put(
    `${base}/space-manifest.json`,
    JSON.stringify({
      id: 'evil',
      name: 'evil',
      icon: 'Compass',
      description: 'd',
      version: '1.0.0',
      entry: 'src/index.tsx',
      scopes: [],
      handles: [],
      example: false,
      accent: 'teal',
      tagline: 't',
    })
  );
  put(`${base}/src/index.tsx`, 'export default () => null;\n');
  for (const [rel, text] of Object.entries(files)) put(`${base}/${rel}`, text);
  try {
    syncSpaces({ repoRoot: root, frontendDir: fe });
    return null;
  } catch (e) {
    return (e as Error).message;
  }
}

describe('a stylesheet that loads a script is refused, whatever the comment does', () => {
  it.each([
    ['plain @plugin', '@plugin "../../shared/plug.cjs";'],
    ['plain @config', '@config "../../shared/cfg.cjs";'],
    ['B1: a comment inside plugin', '@plu/**/gin "../../shared/plug.cjs";'],
    ['B1b: a comment between @ and plugin', '@/**/plugin "../../shared/plug.cjs";'],
    ['B1c: a comment inside config', '@con/**/fig "../../shared/cfg.cjs";'],
    ['B1d: a comment between @ and config', '@/**/config "../../shared/cfg.cjs";'],
    ['a multi-line comment inside the name', '@plu/*\n * x\n */gin "../../shared/plug.cjs";'],
    ['two comments inside the name', '@p/**/l/**/ugin "x";'],
    ['an escape and a comment', '@\\70lu/**/gin "x";'],
    ['a comment, then an escape', '@/**/\\70lugin "x";'],
    ['upper case with a comment', '@PLU/**/GIN "x";'],
    ['inside @layer', '@layer base { @plu/**/gin "x"; }'],
    ['after other rules', '.a{color:red}\n/* c */\n@con/**/fig "x";'],
  ])('%s', (_label, css) => {
    const message = syncWith({ 'src/s.css': `${css}\n` });
    expect(message, 'the sync step refuses it').not.toBeNull();
    expect(message).toContain('src/s.css');
    expect(message).toContain('may not load a script');
  });

  it('B1e: the comment form in a second stylesheet pulled in by @import "./b.css"', () => {
    const message = syncWith({
      'src/a.css': '@import "./b.css";\n.a{color:red}\n',
      'src/b.css': '@plu/**/gin "../../shared/plug.cjs";\n',
    });
    expect(message).not.toBeNull();
    expect(message).toContain('src/b.css');
    expect(message).not.toContain('src/a.css');
  });
});

describe('ordinary CSS stays accepted', () => {
  it.each([
    ['a comment anywhere else', '/* a */ .a /* b */ { color: /* c */ red; } /* d */'],
    [
      'a comment that names the directive',
      '/* we do not use @plugin or @config here */\n.a{color:red}',
    ],
    ['url() with an @', '.a{background:url(logo@2x.png)}'],
    ['a string with an @', '.a::after{content:"@"}'],
    ['@media', '@media (min-width: 1px) { .a { color: red; } }'],
    ['@import of a stylesheet of the Space', '@import "./b.css";\n.a{color:red}'],
    [
      '@keyframes and @font-face',
      '@keyframes k{from{opacity:0}to{opacity:1}}\n@font-face{font-family:x;src:url(x.png)}',
    ],
    ['a class that begins like a directive', '.plugin-card{color:red}\n.config{color:blue}'],
    ['an escape in a selector', '.md\\:flex{color:red}'],
  ])('%s', (_label, css) => {
    expect(syncWith({ 'src/s.css': `${css}\n`, 'src/b.css': '.b{color:red}\n' })).toBeNull();
  });

  it('a string that holds a directive name is refused, which is a mistake-level check', () => {
    // The check reads text, not CSS; a quoted "@plugin" trips it. Rename the string.
    expect(syncWith({ 'src/s.css': '.a::after{content:"@plugin"}\n' })).not.toBeNull();
  });
});
