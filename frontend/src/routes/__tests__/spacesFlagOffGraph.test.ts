/**
 * With the `spaces` release flag off, no Spaces code may be loaded.
 *
 * What the page loads eagerly is what `main.tsx` reaches through static imports (an
 * `import()` or `lazy()` is a separate chunk, fetched only when run). So the static import graph
 * from `main.tsx` must hold no Spaces module: not the Spaces layout, the Space frames, the
 * launcher, the Space screens, the registry or a Space itself. The Space routes and the layout
 * switch reach them only through `import()`, behind the flag.
 *
 * The same graph, started at the console layout, must hold no Spaces module either: that is the
 * layout drawn while the flag is off.
 */
import { existsSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';
import { describe, expect, it } from 'vitest';

const SRC = join(dirname(fileURLToPath(import.meta.url)), '..', '..');

/** Folders and files that are Spaces code (the flag's off side must never load them). */
const SPACES_CODE = [
  'features/spaces/',
  'spaces/',
  'spaces-sdk/',
  'shared/components/layout/SpacesLayout.tsx',
  'shared/components/layout/AppShell.tsx',
  'shared/components/layout/ConsoleFrame.tsx',
  'features/settings/permissions/components/SpaceAssignScreen.tsx',
  'features/chat/components/ChatSessionPage.tsx',
];

function resolveFile(from: string, spec: string): string | null {
  let base: string;
  if (spec.startsWith('@/')) base = join(SRC, spec.slice(2));
  else if (spec.startsWith('.')) base = join(dirname(from), spec);
  else return null;
  const candidates = [
    base,
    `${base}.ts`,
    `${base}.tsx`,
    join(base, 'index.ts'),
    join(base, 'index.tsx'),
  ];
  return candidates.find((c) => existsSync(c) && statSync(c).isFile()) ?? null;
}

/** Static value imports and re-exports only: no `import type`, no `import()`. */
function staticSpecifiers(sf: ts.SourceFile): string[] {
  const out: string[] = [];
  for (const st of sf.statements) {
    if (ts.isImportDeclaration(st) && ts.isStringLiteral(st.moduleSpecifier)) {
      if (!st.importClause?.isTypeOnly) out.push(st.moduleSpecifier.text);
    } else if (
      ts.isExportDeclaration(st) &&
      st.moduleSpecifier &&
      ts.isStringLiteral(st.moduleSpecifier) &&
      !st.isTypeOnly
    ) {
      out.push(st.moduleSpecifier.text);
    }
  }
  return out;
}

/**
 * A route file other than the root and the signed-in layout. The router's code splitter moves a
 * route's component into its own chunk, so the source graph over-reports what the entry loads
 * there. `eagerImportBoundary.test.ts` guards the eager part of those files, and
 * `spacesRouteGate.test.tsx` the three Space routes.
 */
function isSplitRoute(file: string): boolean {
  const rel = relative(SRC, file);
  return (
    rel.startsWith('routes/') &&
    !rel.startsWith('routes/__tests__/') &&
    rel !== 'routes/__root.tsx' &&
    rel !== 'routes/_layout.tsx'
  );
}

/** Every file reachable from `entry` through static imports, with the file that first led to it. */
function reach(entry: string): Map<string, string> {
  const seen = new Map<string, string>([[entry, '']]);
  const queue = [entry];
  while (queue.length) {
    const file = queue.shift()!;
    const sf = ts.createSourceFile(file, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true);
    for (const spec of staticSpecifiers(sf)) {
      const target = resolveFile(file, spec);
      if (!target || seen.has(target) || isSplitRoute(target)) continue;
      seen.set(target, file);
      queue.push(target);
    }
  }
  return seen;
}

function spacesHits(entry: string): string[] {
  const seen = reach(entry);
  return [...seen.keys()]
    .filter((f) => SPACES_CODE.some((p) => relative(SRC, f).startsWith(p)))
    .map((f) => `${relative(SRC, f)} (via ${relative(SRC, seen.get(f)!)})`);
}

describe('flag off: no Spaces code in the static import graph', () => {
  it('main.tsx reaches no Spaces module', () => {
    expect(spacesHits(join(SRC, 'main.tsx'))).toEqual([]);
  });

  it('the console layout reaches no Spaces module', () => {
    const entry = join(SRC, 'shared/components/layout/console/ConsoleLayout.tsx');
    expect(spacesHits(entry)).toEqual([]);
  });

  it('the console layout files name no Space, grant or Space link', () => {
    const files = [...reach(join(SRC, 'shared/components/layout/console/ConsoleLayout.tsx')).keys()]
      .filter((f) => relative(SRC, f).startsWith('shared/components/layout/console/'))
      .sort();
    expect(files.length).toBeGreaterThanOrEqual(4);
    const offenders = files.filter((f) =>
      /canOpenSpace|useOpenableSpaces|ActiveSpaceId|spaceLinks|['"`]spaces\./.test(
        readFileSync(f, 'utf8')
      )
    );
    expect(offenders.map((f) => relative(SRC, f))).toEqual([]);
  });

  it('the walk finds the edges (anti-vacuity)', () => {
    const seen = reach(join(SRC, 'main.tsx'));
    expect(seen.size).toBeGreaterThan(500);
    expect([...seen.keys()].some((f) => f.endsWith('routes/_layout.tsx'))).toBe(true);
  });
});
