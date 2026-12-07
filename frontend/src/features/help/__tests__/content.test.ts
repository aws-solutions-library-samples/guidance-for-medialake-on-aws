/**
 * Help content helpers — the pure part of the in-app guide.
 */
import { describe, expect, it } from 'vitest';
import { CHAPTERS, GUIDE_PAGES, resolveRelative, splitFrontMatter, titleOf } from '../content';

describe('guide pages', () => {
  it('bundles the guide with an index and every numbered chapter in order', () => {
    expect(GUIDE_PAGES.some((p) => p.path === 'index')).toBe(true);
    const orders = CHAPTERS.map((c) => c.order);
    expect(orders).toEqual([...orders].sort((a, b) => a - b));
    expect(CHAPTERS.every((c) => !c.isReference && c.path !== 'index')).toBe(true);
  });
});

describe('resolveRelative', () => {
  it('resolves sibling, nested and parent links relative to the current page', () => {
    expect(resolveRelative('01-orientation', './02-first-pipeline.md')).toEqual({
      path: '02-first-pipeline',
      hash: '',
    });
    expect(resolveRelative('01-orientation', '10-node-reference/s3-copy.md#inputs')).toEqual({
      path: '10-node-reference/s3-copy',
      hash: 'inputs',
    });
    expect(resolveRelative('10-node-reference/s3-copy', '../03-understanding-nodes.md')).toEqual({
      path: '03-understanding-nodes',
      hash: '',
    });
  });

  it('keeps a bare #anchor on the current page', () => {
    expect(resolveRelative('index', '#about-this-guide')).toEqual({
      path: 'index',
      hash: 'about-this-guide',
    });
  });

  it('cannot climb above the guide root', () => {
    expect(resolveRelative('index', '../../../etc/passwd').path).toBe('etc/passwd');
  });
});

describe('splitFrontMatter / titleOf', () => {
  it('separates key: value front matter from the body and unquotes values', () => {
    const { meta, body } = splitFrontMatter(
      '---\nverified_commit: "abc123"\nverified_date: 2026-09-19\n---\n# Title\n\nbody'
    );
    expect(meta).toEqual({ verified_commit: 'abc123', verified_date: '2026-09-19' });
    expect(body).toBe('# Title\n\nbody');
    expect(titleOf(body)).toBe('Title');
  });

  it('leaves a document without front matter untouched', () => {
    expect(splitFrontMatter('# Only\n')).toEqual({ meta: {}, body: '# Only\n' });
    expect(titleOf('no heading')).toBeNull();
  });
});

describe('structurePage', () => {
  it('lifts the title and the goal line out of the body and lists the H2 sections', async () => {
    const { structurePage } = await import('../content');
    const md = [
      '# Assets',
      '',
      '**You want to:** find a file, open it, and',
      'see its *metadata*.',
      '',
      'Intro paragraph.',
      '',
      '## Browsing the list',
      'text',
      '## When it goes wrong',
      'text',
    ].join('\n');
    const page = structurePage(md);
    expect(page.title).toBe('Assets');
    expect(page.goal).toBe('find a file, open it, and see its metadata.');
    expect(page.sections).toEqual([
      { text: 'Browsing the list', slug: 'browsing-the-list' },
      { text: 'When it goes wrong', slug: 'when-it-goes-wrong' },
    ]);
    expect(page.body).toBe(
      'Intro paragraph.\n\n## Browsing the list\ntext\n## When it goes wrong\ntext'
    );
    expect(page.body).not.toContain('# Assets');
    expect(page.body).not.toContain('You want to');
  });

  it('leaves a page without a title or goal untouched', async () => {
    const { structurePage } = await import('../content');
    const md = 'Just text\n\n## One\n';
    const page = structurePage(md);
    expect(page.title).toBeNull();
    expect(page.goal).toBeNull();
    expect(page.body).toBe(md);
  });
});
