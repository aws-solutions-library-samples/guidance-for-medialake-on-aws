/**
 * The user guide's content, bundled from frontend/user-guide at build time.
 *
 * One source of truth: the markdown files in the repo. Chapters are code-split
 * (lazy glob) so the initial bundle does not carry ~100 pages of documentation.
 */

// The guide lives inside the frontend package on purpose: the deployed UI is built
// from an asset containing only `frontend/`, and release bundles drop the repo-root
// documentation tree. A glob reaching outside the package matches nothing in either, which is how
// every guide page once rendered "Page not found" in a deployed environment.
// Relative on purpose: import.meta.glob does not resolve aliases (and Vitest refuses them).
const modules = import.meta.glob('../../../user-guide/**/*.md', {
  query: '?raw',
  import: 'default',
}) as Record<string, () => Promise<string>>;

/** A chapter or reference page, addressed by its path relative to frontend/user-guide (no extension). */
export interface GuidePageRef {
  /** e.g. "01-orientation" or "10-node-reference/s3-copy" */
  path: string;
  /** Sort key: the numeric prefix when present. */
  order: number;
  /** Whether this page lives in the generated node reference. */
  isReference: boolean;
}

function toPath(moduleKey: string): string {
  // keys look like "../../../user-guide/10-node-reference/s3-copy.md"
  const marker = '/user-guide/';
  const i = moduleKey.indexOf(marker);
  const rel = i >= 0 ? moduleKey.slice(i + marker.length) : moduleKey.replace(/^\.\//, '');
  return rel.replace(/\.md$/, '');
}

export const GUIDE_PAGES: GuidePageRef[] = Object.keys(modules)
  .map((key) => {
    const path = toPath(key);
    const m = /^(\d+)-/.exec(path);
    return {
      path,
      order: m ? Number(m[1]) : path === 'index' ? -1 : 999,
      isReference: path.startsWith('10-node-reference/'),
    };
  })
  .sort((a, b) => a.order - b.order || a.path.localeCompare(b.path));

/** Top-level chapters (not the generated reference pages), in reading order. */
export const CHAPTERS: GuidePageRef[] = GUIDE_PAGES.filter(
  (p) => !p.isReference && p.path !== 'index'
);

export async function loadPage(path: string): Promise<string | null> {
  const key = Object.keys(modules).find((k) => toPath(k) === path);
  if (!key) return null;
  return modules[key]();
}

/** The first H1 of a markdown document, or null. */
export function titleOf(markdown: string): string | null {
  const m = /^#\s+(.+?)\s*$/m.exec(markdown);
  return m ? m[1] : null;
}

/** YAML-ish front matter (`key: value` lines between --- fences) and the body without it. */
export function splitFrontMatter(markdown: string): { meta: Record<string, string>; body: string } {
  const m = /^---\n([\s\S]*?)\n---\n?/.exec(markdown);
  if (!m) return { meta: {}, body: markdown };
  const meta: Record<string, string> = {};
  for (const line of m[1].split('\n')) {
    const kv = /^([A-Za-z_][\w-]*):\s*(.*)$/.exec(line);
    if (kv) meta[kv[1]] = kv[2].replace(/^["']|["']$/g, '');
  }
  return { meta, body: markdown.slice(m[0].length) };
}

/** Resolve a relative markdown link from `fromPath` to a guide page path. */
export function resolveRelative(fromPath: string, href: string): { path: string; hash: string } {
  const [target, hash = ''] = href.split('#');
  if (!target) return { path: fromPath, hash };
  const baseParts = fromPath.split('/').slice(0, -1);
  const parts = [...baseParts];
  for (const seg of target.replace(/\.md$/, '').split('/')) {
    if (seg === '..') parts.pop();
    else if (seg !== '.' && seg !== '') parts.push(seg);
  }
  return { path: parts.join('/'), hash };
}

/** The structure a chapter page renders around its markdown. */
export interface GuidePageStructure {
  /** The H1 text, or null when the page has none. */
  title: string | null;
  /** The `**You want to:** …` lead, without the label, or null. */
  goal: string | null;
  /** H2 headings in order, for the "On this page" outline. */
  sections: { text: string; slug: string }[];
  /** Markdown with the H1 and the goal line removed (they are rendered as the header). */
  body: string;
}

/** Strip inline markdown to plain text for headings and the goal line. */
function plain(md: string): string {
  return md
    .replace(/`([^`]*)`/g, '$1')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[*_]/g, '')
    .trim();
}

/** Same slug rule the rendered headings use (MarkdownBody.headingSlug). */
function slug(text: string): string {
  return text
    .toLowerCase()
    .replace(/[`*_]/g, '')
    .replace(/[^a-z0-9\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-');
}

/**
 * Split a chapter into header pieces and body. Only the FIRST H1 and a goal line
 * that directly follows it are lifted; everything else is left to markdown.
 */
export function structurePage(body: string): GuidePageStructure {
  const lines = body.split('\n');
  let title: string | null = null;
  let goal: string | null = null;
  let i = 0;
  while (i < lines.length && lines[i].trim() === '') i += 1;
  const h1 = /^#\s+(.+?)\s*$/.exec(lines[i] ?? '');
  if (h1) {
    title = h1[1];
    i += 1;
    while (i < lines.length && lines[i].trim() === '') i += 1;
    // The goal paragraph may wrap onto following lines; take it up to the blank line.
    const lead = /^\*\*You want to:\*\*\s*(.*)$/.exec(lines[i] ?? '');
    if (lead) {
      const parts = [lead[1]];
      i += 1;
      while (i < lines.length && lines[i].trim() !== '') {
        parts.push(lines[i].trim());
        i += 1;
      }
      goal = plain(parts.join(' '));
    }
  }
  const rest = h1 ? lines.slice(i).join('\n').replace(/^\n+/, '') : body;
  const sections = [...rest.matchAll(/^##\s+(.+?)\s*$/gm)].map((m) => {
    const text = plain(m[1]);
    return { text, slug: slug(text) };
  });
  return { title, goal, sections, body: rest };
}
