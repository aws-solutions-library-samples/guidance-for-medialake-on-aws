/**
 * Guide search ranks title hits over heading hits over body hits, requires every
 * term, and deep-links to the heading that matched.
 */

import { describe, expect, it } from 'vitest';
import { scorePages, searchGuide } from '../search';

type Page = Parameters<typeof scorePages>[0][number];
const page = (p: Partial<Page> & { path: string }): Page => ({
  title: p.path,
  headings: [],
  text: '',
  isReference: false,
  ...p,
});

describe('scorePages', () => {
  const pages = [
    page({ path: 'a', title: 'Deploying', text: 'deploy a pipeline' }),
    page({
      path: 'b',
      title: 'Canvas',
      headings: [{ text: 'Deploy from here', slug: 'deploy-from-here' }],
      text: 'build',
    }),
    page({ path: 'c', title: 'Other', text: 'you can deploy later' }),
    page({ path: 'r', title: 'Node', text: 'deploy deploy', isReference: true }),
  ];

  it('ranks title > heading > body and links to the matching heading', () => {
    const hits = scorePages(pages, 'deploy');
    expect(hits.map((h) => h.path).slice(0, 2)).toEqual(['a', 'b']);
    expect(hits.find((h) => h.path === 'b')?.anchor).toBe('deploy-from-here');
  });

  it('requires every term to appear on the page', () => {
    expect(scorePages(pages, 'deploy later').map((h) => h.path)).toEqual(['c']);
  });

  it('ignores one-letter noise and returns nothing for an empty query', () => {
    expect(scorePages(pages, ' a ')).toEqual([]);
    expect(scorePages(pages, '')).toEqual([]);
  });

  it('builds an excerpt around the match', () => {
    const long = page({ path: 'l', text: `${'x '.repeat(100)}needle here${' y'.repeat(100)}` });
    const [hit] = scorePages([long], 'needle');
    expect(hit.snippet).toContain('needle here');
    expect(hit.snippet.startsWith('…')).toBe(true);
  });
});

describe('searchGuide (bundled guide)', () => {
  it('finds the getting-started chapter', async () => {
    const hits = await searchGuide('sample data');
    expect(hits.some((h) => h.path === '11-getting-started')).toBe(true);
  });
});
