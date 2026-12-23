/**
 * Reads the Spaces SDK from source, without importing it (the entry points pull in most of
 * the application): what each entry point exports, and which story covers each export.
 *
 * An export is covered when a story that Storybook shows, in the "Spaces SDK" section under
 * that entry point's group, imports the name from the entry point's own alias and really
 * shows it: the name is a JSX tag or the callee of a call, inside the story or inside a
 * helper the story reaches. A bare reference, an argument, a comment or a string does not
 * count. A story that takes the name from the application does not count either: it would
 * prove nothing about the entry point.
 *
 * The title is read from the default export only. A story is left out when the meta's
 * `excludeStories` or `includeStories` removes it, or when a `!dev` tag hides it.
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import ts from 'typescript';

const HERE = dirname(fileURLToPath(import.meta.url));
export const SDK_DIR = join(HERE, '..');
export const FRONTEND_DIR = join(HERE, '../../..');

export const ENTRY_POINTS = ['ui', 'media', 'data', 'shell', 'agents'] as const;
export type EntryPoint = (typeof ENTRY_POINTS)[number];

/** The group name each entry point has under "Spaces SDK" in Storybook. */
export const STORY_GROUP: Record<EntryPoint, string> = {
  ui: 'UI',
  media: 'Media',
  data: 'Data',
  shell: 'Shell',
  agents: 'Agents',
};

export const SECTION = 'Spaces SDK';

const parse = (file: string, source: string) =>
  ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);

const isExported = (node: ts.Node) =>
  ts.canHaveModifiers(node) &&
  !!ts.getModifiers(node)?.some((m) => m.kind === ts.SyntaxKind.ExportKeyword);
const isDefault = (node: ts.Node) =>
  ts.canHaveModifiers(node) &&
  !!ts.getModifiers(node)?.some((m) => m.kind === ts.SyntaxKind.DefaultKeyword);

function bindingNames(name: ts.BindingName, out: string[]) {
  if (ts.isIdentifier(name)) out.push(name.text);
  else for (const el of name.elements) if (!ts.isOmittedExpression(el)) bindingNames(el.name, out);
}

/**
 * Value exports of an entry point's file. Type-only exports are left out (a type has no
 * story). Forms that hide names from the check come back as markers that start with `* `
 * (`* from 'x'`, `* as ns from 'x'`) or as `default`, so a test can refuse them.
 */
export function exportedValues(file: string, source: string): string[] {
  const out: string[] = [];
  parse(file, source).forEachChild((node) => {
    if (ts.isExportDeclaration(node)) {
      if (node.isTypeOnly) return;
      const from = node.moduleSpecifier?.getText();
      const clause = node.exportClause;
      if (!clause) out.push(`* from ${from}`);
      else if (ts.isNamespaceExport(clause)) out.push(`* as ${clause.name.text} from ${from}`);
      else for (const spec of clause.elements) if (!spec.isTypeOnly) out.push(spec.name.text);
    } else if (ts.isExportAssignment(node)) {
      out.push('default');
    } else if (!isExported(node)) {
      return;
    } else if (isDefault(node)) {
      out.push('default');
    } else if (
      (ts.isFunctionDeclaration(node) ||
        ts.isClassDeclaration(node) ||
        ts.isEnumDeclaration(node)) &&
      node.name
    ) {
      out.push(node.name.text);
    } else if (ts.isVariableStatement(node)) {
      for (const d of node.declarationList.declarations) bindingNames(d.name, out);
    }
  });
  return out;
}

/** Every value an entry point exports: what its `index.ts` re-exports or defines. */
export function entryExports(entry: EntryPoint, dir = SDK_DIR): string[] {
  const file = join(dir, entry, 'index.ts');
  return [...new Set(exportedValues(file, readFileSync(file, 'utf8')))].sort();
}

export interface StoryFile {
  file: string;
  source: string;
}

interface StoryFacts {
  title: string | undefined;
  /** Number of stories Storybook shows. */
  stories: number;
  /** Per entry point: the names those stories really show. */
  shown: Map<string, Set<string>>;
}

const unwrap = (node: ts.Expression): ts.Expression => {
  let n = node;
  while (ts.isParenthesizedExpression(n) || ts.isAsExpression(n) || ts.isSatisfiesExpression(n))
    n = n.expression;
  return n;
};

const stringsOf = (node: ts.Expression | undefined): string[] | undefined => {
  if (!node) return undefined;
  const n = unwrap(node);
  if (ts.isArrayLiteralExpression(n))
    return n.elements.flatMap((e) => (ts.isStringLiteralLike(e) ? [e.text] : []));
  if (ts.isStringLiteralLike(n)) return [n.text];
  return undefined;
};

const prop = (obj: ts.ObjectLiteralExpression, name: string): ts.Expression | undefined => {
  for (const p of obj.properties)
    if (ts.isPropertyAssignment(p) && p.name.getText() === name) return p.initializer;
  return undefined;
};

/** Does Storybook's `excludeStories` / `includeStories` pattern select `name`? */
const matches = (pattern: ts.Expression | undefined, name: string): boolean | undefined => {
  if (!pattern) return undefined;
  const n = unwrap(pattern);
  if (ts.isRegularExpressionLiteral(n)) {
    const m = /^\/(.*)\/([a-z]*)$/s.exec(n.text);
    return m ? new RegExp(m[1], m[2]).test(name) : undefined;
  }
  return stringsOf(n)?.includes(name);
};

/** The leftmost identifier of `a`, `a.b` or `a.b.c`. */
function rootIdentifier(expr: ts.Node): string | undefined {
  let n: ts.Node = expr;
  while (ts.isPropertyAccessExpression(n) || ts.isElementAccessExpression(n)) n = n.expression;
  return ts.isIdentifier(n) ? n.text : undefined;
}

function storyFacts(story: StoryFile): StoryFacts {
  const sf = parse(story.file, story.source);

  const imported = new Map<string, { entry: string; imported: string }>();
  const declarations = new Map<string, ts.Node>();
  let defaultExport: ts.Expression | undefined;
  const exportedStories: Array<{ name: string; init: ts.Expression }> = [];

  sf.forEachChild((node) => {
    if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
      const m = /^@medialake\/spaces-sdk\/(\w+)$/.exec(node.moduleSpecifier.text);
      const bindings = node.importClause?.namedBindings;
      if (m && !node.importClause?.isTypeOnly && bindings && ts.isNamedImports(bindings))
        for (const el of bindings.elements)
          if (!el.isTypeOnly)
            imported.set(el.name.text, {
              entry: m[1],
              imported: (el.propertyName ?? el.name).text,
            });
      return;
    }
    if (ts.isExportAssignment(node)) {
      defaultExport = node.expression;
      return;
    }
    if (ts.isFunctionDeclaration(node) || ts.isClassDeclaration(node)) {
      if (node.name) declarations.set(node.name.text, node);
    }
    if (ts.isVariableStatement(node)) {
      for (const d of node.declarationList.declarations) {
        if (!ts.isIdentifier(d.name) || !d.initializer) continue;
        declarations.set(d.name.text, d.initializer);
        if (isExported(node)) exportedStories.push({ name: d.name.text, init: d.initializer });
      }
    }
  });

  // The meta object: `export default { .. }` or `export default meta` with a top-level `meta`.
  let meta: ts.ObjectLiteralExpression | undefined;
  if (defaultExport) {
    let e = unwrap(defaultExport);
    if (ts.isIdentifier(e)) {
      const d = declarations.get(e.text);
      if (d && ts.isExpression(d)) e = unwrap(d);
    }
    if (ts.isObjectLiteralExpression(e)) meta = e;
  }
  const titleNode = meta && prop(meta, 'title');
  const title = titleNode && ts.isStringLiteralLike(titleNode) ? titleNode.text : undefined;
  const metaHidden = !!stringsOf(meta && prop(meta, 'tags'))?.includes('!dev');
  const exclude = meta && prop(meta, 'excludeStories');
  const include = meta && prop(meta, 'includeStories');

  const counted = metaHidden
    ? []
    : exportedStories.filter(({ name, init }) => {
        const obj = unwrap(init);
        const isStory =
          ts.isObjectLiteralExpression(obj) ||
          ts.isArrowFunction(obj) ||
          ts.isFunctionExpression(obj);
        if (!isStory) return false;
        if (matches(exclude, name)) return false;
        if (include && matches(include, name) === false) return false;
        if (ts.isObjectLiteralExpression(obj) && stringsOf(prop(obj, 'tags'))?.includes('!dev'))
          return false;
        return true;
      });

  // Everything a counted story reaches: its own code, and top-level helpers it names.
  const reached = new Set<ts.Node>();
  const queue: ts.Node[] = counted.map((s) => s.init);
  while (queue.length) {
    const node = queue.pop()!;
    if (reached.has(node)) continue;
    reached.add(node);
    const visit = (n: ts.Node) => {
      if (ts.isIdentifier(n)) {
        const decl = declarations.get(n.text);
        if (decl && !reached.has(decl)) queue.push(decl);
      }
      ts.forEachChild(n, visit);
    };
    visit(node);
  }

  const shown = new Map<string, Set<string>>();
  const note = (id: string | undefined) => {
    const hit = id ? imported.get(id) : undefined;
    if (!hit) return;
    if (!shown.has(hit.entry)) shown.set(hit.entry, new Set());
    shown.get(hit.entry)!.add(hit.imported);
  };
  const scan = (n: ts.Node) => {
    if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) note(rootIdentifier(n.tagName));
    else if (ts.isCallExpression(n) || ts.isNewExpression(n)) note(rootIdentifier(n.expression));
    ts.forEachChild(n, scan);
  };
  for (const node of reached) scan(node);

  return { title, stories: counted.length, shown };
}

/** Problems with the story files themselves: they must all sit in the one section. */
export function sectionProblems(stories: StoryFile[]): string[] {
  const problems: string[] = [];
  for (const story of stories) {
    const { title, stories: count } = storyFacts(story);
    if (!title || !title.startsWith(`${SECTION}/`))
      problems.push(`${story.file}: title ${JSON.stringify(title)} is not under "${SECTION}/"`);
    else if (!(Object.values(STORY_GROUP) as string[]).includes(title.split('/')[1]))
      problems.push(`${story.file}: group "${title.split('/')[1]}" is not an entry point group`);
    if (count === 0) problems.push(`${story.file}: no exported story that Storybook shows`);
  }
  return problems;
}

/** `entry:name` for every export that no story covers. */
export function uncovered(
  exportsByEntry: Record<EntryPoint, string[]>,
  stories: StoryFile[]
): string[] {
  const facts = stories.map((s) => storyFacts(s));
  const missing: string[] = [];
  for (const entry of ENTRY_POINTS) {
    const prefix = `${SECTION}/${STORY_GROUP[entry]}`;
    for (const name of exportsByEntry[entry]) {
      const covered = facts.some(
        (f) =>
          (f.title === prefix || f.title?.startsWith(`${prefix}/`)) &&
          f.stories > 0 &&
          f.shown.get(entry)?.has(name)
      );
      if (!covered) missing.push(`${entry}:${name}`);
    }
  }
  return missing;
}

export function storyFiles(dir = SDK_DIR): StoryFile[] {
  const root = join(dir, 'stories');
  if (!existsSync(root)) return [];
  return readdirSync(root)
    .filter((f) => /\.stories\.tsx$/.test(f))
    .sort()
    .map((f) => ({ file: `stories/${f}`, source: readFileSync(join(root, f), 'utf8') }));
}

export function allExports(dir = SDK_DIR): Record<EntryPoint, string[]> {
  return Object.fromEntries(ENTRY_POINTS.map((e) => [e, entryExports(e, dir)])) as Record<
    EntryPoint,
    string[]
  >;
}
