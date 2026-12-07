/**
 * Full-text search over the bundled user guide.
 *
 * The guide ships with the app (see content.ts), so search is local: load every
 * page once (cached for the session), then score pages by where the terms occur —
 * title hits outrank heading hits outrank body hits. No index to build or keep in
 * sync, and it works offline. ~110 short markdown pages search in well under a
 * frame once loaded.
 */

import { headingSlug } from '@/shared/components/ui/markdown';
import { GUIDE_PAGES, loadPage, splitFrontMatter, titleOf } from './content';

export interface GuideSearchHit {
  path: string;
  title: string;
  /** Plain-text excerpt around the first body match. */
  snippet: string;
  /** Slug of the first heading that contains a term, for deep-linking. */
  anchor?: string;
  score: number;
}

interface IndexedPage {
  path: string;
  title: string;
  headings: { text: string; slug: string }[];
  text: string;
  isReference: boolean;
}

let cache: Promise<IndexedPage[]> | null = null;

/** Strip markdown to searchable prose. */
function toPlain(md: string): string {
  return md
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/[*_>|]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

async function buildIndex(): Promise<IndexedPage[]> {
  const pages = await Promise.all(
    GUIDE_PAGES.map(async (p) => {
      const raw = (await loadPage(p.path)) ?? '';
      const { body } = splitFrontMatter(raw);
      const headings = [...body.matchAll(/^#{2,4}\s+(.+?)\s*$/gm)].map((m) => ({
        text: toPlain(m[1]),
        // The rendered heading id: MarkdownBody slugs the heading's visible text.
        slug: headingSlug(toPlain(m[1])),
      }));
      return {
        path: p.path,
        title: titleOf(body) ?? p.path,
        headings,
        text: toPlain(body),
        isReference: p.isReference,
      };
    })
  );
  return pages;
}

function loadIndex(): Promise<IndexedPage[]> {
  cache ??= buildIndex().catch((error) => {
    cache = null;
    throw error;
  });
  return cache;
}

function snippetAround(text: string, term: string, radius = 70): string {
  const i = text.toLowerCase().indexOf(term);
  if (i < 0) return text.slice(0, radius * 2) + (text.length > radius * 2 ? '…' : '');
  const start = Math.max(i - radius, 0);
  const end = Math.min(i + term.length + radius, text.length);
  return `${start > 0 ? '…' : ''}${text.slice(start, end)}${end < text.length ? '…' : ''}`;
}

/** Score pages against `query`. Every term must appear somewhere on the page. */
export function scorePages(pages: IndexedPage[], query: string, limit = 8): GuideSearchHit[] {
  const terms = query
    .toLowerCase()
    .split(/\s+/)
    .map((s) => s.trim())
    .filter((s) => s.length >= 2);
  if (terms.length === 0) return [];

  const hits: GuideSearchHit[] = [];
  for (const page of pages) {
    const title = page.title.toLowerCase();
    const text = page.text.toLowerCase();
    let score = 0;
    let all = true;
    let anchor: string | undefined;
    for (const term of terms) {
      const inTitle = title.includes(term);
      const heading = page.headings.find((h) => h.text.toLowerCase().includes(term));
      const bodyCount = text.split(term).length - 1;
      if (!inTitle && !heading && bodyCount === 0) {
        all = false;
        break;
      }
      score += (inTitle ? 10 : 0) + (heading ? 4 : 0) + Math.min(bodyCount, 5);
      anchor ??= heading?.slug;
    }
    if (!all) continue;
    // Chapters before generated node pages at equal relevance.
    if (page.isReference) score -= 1;
    hits.push({
      path: page.path,
      title: page.title,
      snippet: snippetAround(page.text, terms[0]),
      anchor,
      score,
    });
  }
  return hits.sort((a, b) => b.score - a.score || a.path.localeCompare(b.path)).slice(0, limit);
}

export async function searchGuide(query: string, limit?: number): Promise<GuideSearchHit[]> {
  return scorePages(await loadIndex(), query, limit);
}
