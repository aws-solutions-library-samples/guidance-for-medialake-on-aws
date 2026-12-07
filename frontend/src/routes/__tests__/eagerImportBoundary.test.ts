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
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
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
