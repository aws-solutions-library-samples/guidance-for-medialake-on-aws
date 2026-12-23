/**
 * Eager-import boundary guard.
 *
 * The router splits a route's `component` (and the other *Component options)
 * into its own chunk, but everything else in a route file — loaders,
 * `validateSearch`, module-level code — stays in the ENTRY chunk. A value
 * imported from a feature barrel (`@/features/<x>`) and referenced outside the
 * component functions therefore drags that barrel's entire UI graph into the
 * entry on every page. Measured on this app: two such imports kept the whole
 * asset-detail UI, the entity view renderer and the MapLibre engine (~1 MB raw)
 * in the entry chunk (entry 4.8 MB -> 2.4 MB raw once removed).
 *
 * Shell modules (mounted on every page) may only import barrels of shell-tier
 * features; everything else must come from a leaf module.
 */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', '..');
const COMPONENT_KEYS = new Set([
  'component',
  'errorComponent',
  'pendingComponent',
  'notFoundComponent',
]);
/** Features that legitimately live in the shell (loaded on every page anyway). */
const SHELL_TIER_FEATURES = new Set([
  'auth',
  'onboarding',
  'me',
  'chat',
  'notifications',
  'uploads',
  'asset-bin',
  'config',
  'layout',
  'theme-management',
  'search',
]);
const SHELL_DIRS = [
  'shared/components/layout',
  'features/chat/runtime',
  'features/chat/components',
  'features/chat/dock',
];
const SHELL_FILES = ['App.tsx', 'main.tsx', 'router.tsx'];

function walk(dir: string, out: string[] = []): string[] {
  for (const e of readdirSync(dir)) {
    const p = join(dir, e);
    if (statSync(p).isDirectory()) {
      if (!/__tests__|__mocks__/.test(e)) walk(p, out);
    } else if (/\.tsx?$/.test(e) && !/\.(test|stories)\.|\.d\.ts$/.test(e)) out.push(p);
  }
  return out;
}

const BARREL = /^@\/features\/([a-z0-9-]+)$/;

function barrelImports(sf: ts.SourceFile) {
  const out: Array<{ feature: string; names: string[]; typeOnly: boolean }> = [];
  for (const st of sf.statements) {
    if (!ts.isImportDeclaration(st) || !ts.isStringLiteral(st.moduleSpecifier)) continue;
    const m = BARREL.exec(st.moduleSpecifier.text);
    if (!m || !st.importClause) continue;
    const names: string[] = [];
    const nb = st.importClause.namedBindings;
    if (nb && ts.isNamedImports(nb))
      for (const el of nb.elements) if (!el.isTypeOnly) names.push(el.name.text);
    if (st.importClause.name) names.push(st.importClause.name.text);
    out.push({
      feature: m[1],
      names,
      typeOnly: !!st.importClause.isTypeOnly || names.length === 0,
    });
  }
  return out;
}

/**
 * Top-level declarations the router's code splitter moves out with the
 * component: the identifiers assigned to the *Component options plus every
 * top-level declaration reachable from them. Inline `component: () => …` arrows
 * are split as well.
 */
function componentTier(sf: ts.SourceFile) {
  const decls = new Map<string, ts.Node>();
  for (const st of sf.statements) {
    if (ts.isFunctionDeclaration(st) && st.name) decls.set(st.name.text, st);
    if (ts.isVariableStatement(st))
      for (const d of st.declarationList.declarations)
        if (ts.isIdentifier(d.name)) decls.set(d.name.text, d);
  }
  const roots: ts.Node[] = [];
  const visit = (n: ts.Node) => {
    if (ts.isPropertyAssignment(n) && ts.isIdentifier(n.name) && COMPONENT_KEYS.has(n.name.text)) {
      roots.push(n.initializer);
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  const tierDecls = new Set<ts.Node>();
  const tierInline = new Set<ts.Node>();
  const queue: ts.Node[] = [];
  const idents = (n: ts.Node, out: string[] = []) => {
    if (ts.isIdentifier(n)) out.push(n.text);
    // forEachChild stops when the callback returns truthy; never return `out`.
    ts.forEachChild(n, (c) => {
      idents(c, out);
    });
    return out;
  };
  for (const r of roots) {
    if (ts.isIdentifier(r) && decls.has(r.text)) queue.push(decls.get(r.text)!);
    else tierInline.add(r);
  }
  for (const r of tierInline)
    for (const id of idents(r)) if (decls.has(id)) queue.push(decls.get(id)!);
  // The `Route` definition is the eager object itself; components reference it
  // (`Route.useParams()`), which must not pull the loader into the tier.
  const isRouteDefinition = (d: ts.Node) =>
    ts.isVariableDeclaration(d) &&
    !!d.initializer &&
    /createFileRoute|createLazyFileRoute/.test(d.initializer.getText());
  while (queue.length) {
    const d = queue.shift()!;
    if (tierDecls.has(d) || isRouteDefinition(d)) continue;
    tierDecls.add(d);
    for (const id of idents(d)) if (decls.has(id)) queue.push(decls.get(id)!);
  }
  return { tierDecls, tierInline };
}

/** References to `names` from EAGER code: anything not inside the component tier. */
function eagerReferences(sf: ts.SourceFile, names: Set<string>) {
  const { tierDecls, tierInline } = componentTier(sf);
  const hits: string[] = [];
  const visit = (n: ts.Node, inside: boolean) => {
    if (ts.isImportDeclaration(n)) return;
    const nowInside = inside || tierDecls.has(n) || tierInline.has(n);
    if (!nowInside && ts.isIdentifier(n) && names.has(n.text)) {
      const parent = n.parent;
      if (!(ts.isPropertyAssignment(parent) && parent.name === n))
        hits.push(`${n.text}@${sf.getLineAndCharacterOfPosition(n.getStart()).line + 1}`);
    }
    ts.forEachChild(n, (c) => visit(c, nowInside));
  };
  visit(sf, false);
  return hits;
}

describe('eager import boundary', () => {
  it('route files reference non-shell feature-barrel values only from component code', () => {
    const offenders: string[] = [];
    for (const file of walk(join(SRC, 'routes'))) {
      const sf = ts.createSourceFile(
        file,
        readFileSync(file, 'utf8'),
        ts.ScriptTarget.Latest,
        true
      );
      // Shell-tier barrels are eager anyway (the shell imports them), so a loader
      // using them costs nothing extra.
      const imports = barrelImports(sf).filter(
        (i) => !i.typeOnly && !SHELL_TIER_FEATURES.has(i.feature)
      );
      if (imports.length === 0) continue;
      const hits = eagerReferences(sf, new Set(imports.flatMap((i) => i.names)));
      if (hits.length) offenders.push(`${relative(SRC, file)}: ${hits.join(', ')}`);
    }
    expect(offenders, 'import these from leaf modules instead').toEqual([]);
  });

  it('shell modules import only shell-tier feature barrels', () => {
    const offenders: string[] = [];
    const files = [
      ...SHELL_DIRS.flatMap((d) => walk(join(SRC, d))),
      ...SHELL_FILES.map((f) => join(SRC, f)),
    ];
    for (const file of files) {
      const sf = ts.createSourceFile(
        file,
        readFileSync(file, 'utf8'),
        ts.ScriptTarget.Latest,
        true
      );
      for (const i of barrelImports(sf))
        if (!i.typeOnly && !SHELL_TIER_FEATURES.has(i.feature))
          offenders.push(
            `${relative(SRC, file)} -> @/features/${i.feature} (${i.names.join(', ')})`
          );
    }
    expect(offenders, 'shell code must import non-shell features from leaf modules').toEqual([]);
  });
});

/**
 * Whether the import `spec` of `file` lands in `dir`: the folder itself, or a file below it.
 * A neighbour that shares the name's prefix (`spaces-sdk` beside `spaces`) is another folder.
 */
function resolvesInto(dir: string, file: string, spec: string): boolean {
  let target: string;
  if (spec.startsWith('@/')) target = join(SRC, spec.slice(2));
  else if (spec.startsWith('.')) target = join(dirname(file), spec);
  else return false;
  return target === dir || target.startsWith(dir + sep);
}

/** Every module specifier a file imports, re-exports or loads with `import()`. */
function specifiers(sf: ts.SourceFile): string[] {
  const out: string[] = [];
  const visit = (n: ts.Node) => {
    if (
      (ts.isImportDeclaration(n) || ts.isExportDeclaration(n)) &&
      n.moduleSpecifier &&
      ts.isStringLiteral(n.moduleSpecifier)
    ) {
      out.push(n.moduleSpecifier.text);
    }
    if (
      ts.isCallExpression(n) &&
      n.expression.kind === ts.SyntaxKind.ImportKeyword &&
      n.arguments[0] &&
      ts.isStringLiteralLike(n.arguments[0])
    ) {
      out.push(n.arguments[0].text);
    }
    ts.forEachChild(n, visit);
  };
  visit(sf);
  return out;
}

/**
 * Spaces: no Space is reachable from the entry chunk.
 *
 * The generated copy in `src/spaces/` is reached only through the registry's lazy
 * `import.meta.glob` tables. A static import of it from anywhere else, or an `eager: true`
 * glob, would pull Space code into whatever chunk imports that file.
 */
describe('eager import boundary: Spaces', () => {
  const SPACES_DIR = join(SRC, 'spaces');
  const REGISTRY = join(SRC, 'features/spaces/registry.ts');

  const resolvesIntoSpaces = (file: string, spec: string) => resolvesInto(SPACES_DIR, file, spec);

  function globCalls(sf: ts.SourceFile) {
    const calls: Array<{ pattern: string; eager: boolean }> = [];
    const visit = (n: ts.Node) => {
      if (ts.isCallExpression(n) && n.expression.getText(sf) === 'import.meta.glob') {
        const [first, options] = n.arguments;
        const eager =
          !!options &&
          ts.isObjectLiteralExpression(options) &&
          options.properties.some(
            (p) =>
              ts.isPropertyAssignment(p) &&
              p.name.getText(sf) === 'eager' &&
              p.initializer.kind !== ts.SyntaxKind.FalseKeyword
          );
        calls.push({ pattern: first && ts.isStringLiteralLike(first) ? first.text : '?', eager });
      }
      ts.forEachChild(n, visit);
    };
    visit(sf);
    return calls;
  }

  const sources = walk(SRC).filter((f) => !f.startsWith(SPACES_DIR + sep));

  it('no source file outside the generated copy imports a Space', () => {
    const offenders: string[] = [];
    for (const file of sources) {
      const sf = ts.createSourceFile(
        file,
        readFileSync(file, 'utf8'),
        ts.ScriptTarget.Latest,
        true
      );
      for (const spec of specifiers(sf))
        if (resolvesIntoSpaces(file, spec)) offenders.push(`${relative(SRC, file)} -> ${spec}`);
    }
    expect(offenders, 'reach Spaces through features/spaces/registry.ts only').toEqual([]);
  });

  it('only the registry globs the generated copy, and every glob is lazy', () => {
    const offenders: string[] = [];
    let registryGlobs = 0;
    const patterns: string[] = [];
    for (const file of sources) {
      const sf = ts.createSourceFile(
        file,
        readFileSync(file, 'utf8'),
        ts.ScriptTarget.Latest,
        true
      );
      for (const call of globCalls(sf)) {
        if (!call.pattern.includes('spaces/')) continue;
        if (file === REGISTRY) {
          registryGlobs += 1;
          patterns.push(call.pattern);
        }
        if (file !== REGISTRY || call.eager)
          offenders.push(`${relative(SRC, file)}: glob ${call.pattern} eager=${call.eager}`);
      }
    }
    expect(offenders).toEqual([]);
    expect(registryGlobs, 'the registry has an entry, a manifest and a locales glob').toBe(3);
    expect(patterns).toContain('/src/spaces/*/locales/*.json');
  });

  it('the shell modules that choose a frame import no Space and no registry', () => {
    const offenders: string[] = [];
    for (const dir of ['shared/components/layout', 'features/spaces/components']) {
      const root = join(SRC, dir);
      if (!existsSync(root)) continue; // the folder may not exist yet
      const files = walk(root);
      for (const file of files) {
        const sf = ts.createSourceFile(
          file,
          readFileSync(file, 'utf8'),
          ts.ScriptTarget.Latest,
          true
        );
        for (const spec of specifiers(sf))
          if (resolvesIntoSpaces(file, spec) || /spaces\/registry$/.test(spec)) {
            // Only the Space route component may load Spaces, and it does so lazily.
            if (!file.endsWith('SpaceRoute.tsx'))
              offenders.push(`${relative(SRC, file)} -> ${spec}`);
          }
      }
    }
    expect(offenders).toEqual([]);
  });
});

/**
 * Spaces SDK: only Spaces reach the SDK.
 *
 * `frontend/src/spaces-sdk/` re-exports most of the application (the chat runtime, the
 * players, the search hooks), so an import of it from shell or route code would drag all of
 * that into the entry chunk. The SDK is for Spaces; the Spaces themselves load lazily
 * (see above).
 */
describe('eager import boundary: Spaces SDK', () => {
  const SDK_DIR = join(SRC, 'spaces-sdk');
  const SPACES_DIR = join(SRC, 'spaces');
  const reachesSdk = (file: string, spec: string) =>
    /^@medialake\/spaces-sdk(\/|$)/.test(spec) || resolvesInto(SDK_DIR, file, spec);

  it('no application file outside the SDK and the Spaces imports the SDK', () => {
    const offenders: string[] = [];
    for (const file of walk(SRC)) {
      if (file.startsWith(SDK_DIR + sep) || file.startsWith(SPACES_DIR + sep)) continue;
      const sf = ts.createSourceFile(
        file,
        readFileSync(file, 'utf8'),
        ts.ScriptTarget.Latest,
        true
      );
      for (const spec of specifiers(sf))
        if (reachesSdk(file, spec)) offenders.push(`${relative(SRC, file)} -> ${spec}`);
    }
    expect(offenders, 'only a Space may import the SDK').toEqual([]);
  });

  it('the SDK entry points are plain re-exports with no side effects of their own', () => {
    const offenders: string[] = [];
    for (const entry of ['ui', 'media', 'data', 'shell', 'agents']) {
      const file = join(SDK_DIR, entry, 'index.ts');
      const sf = ts.createSourceFile(
        file,
        readFileSync(file, 'utf8'),
        ts.ScriptTarget.Latest,
        true
      );
      for (const st of sf.statements)
        if (!ts.isExportDeclaration(st))
          offenders.push(`${entry}/index.ts: ${ts.SyntaxKind[st.kind]}`);
    }
    expect(offenders).toEqual([]);
  });
});

/**
 * The path helper both Spaces guards use: an import resolves into a folder when it is the
 * folder itself or a file below it. A neighbour with the same prefix (`spaces-sdk`, `spacesx`)
 * is another folder.
 */
describe('eager import boundary: folder membership', () => {
  const file = join(SRC, 'routes', 'x.tsx');
  const spaces = join(SRC, 'spaces');

  it.each([
    ["import '@/spaces'", '@/spaces', true],
    ["import '../spaces'", '../spaces', true],
    ["import '@/spaces/agents/src/index'", '@/spaces/agents/src/index', true],
    ["import '../spaces/agents'", '../spaces/agents', true],
    ["import '@/spaces-sdk/ui'", '@/spaces-sdk/ui', false],
    ["import '@/spacesx/a'", '@/spacesx/a', false],
    ["import '../spacesx'", '../spacesx', false],
    ["import '@/features/spaces/registry'", '@/features/spaces/registry', false],
    ['a package named spaces', 'spaces', false],
  ])('%s', (_label, spec, expected) => {
    expect(resolvesInto(spaces, file, spec)).toBe(expected);
  });
});
