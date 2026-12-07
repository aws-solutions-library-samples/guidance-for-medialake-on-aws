/** webSources — reading a web-verified entity's sources from untrusted metadata. */
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

const { logger } = await import('@/utils/logger');
const { readWebSearchedAt, readWebSources, WEB_SOURCE_METADATA_KEYS } =
  await import('../webSources');

describe('readWebSources', () => {
  it('reads a valid list as url, title, site and publication date', () => {
    expect(
      readWebSources({
        webSources: [
          {
            url: 'https://www.example.com/about',
            title: '  About Example Bank  ',
            publishedAt: '2026-03-01T00:00:00Z',
          },
          { url: 'http://news.example.org/a', title: 'Dara Hartfield joins Example News' },
        ],
      })
    ).toEqual([
      {
        url: 'https://www.example.com/about',
        title: 'About Example Bank',
        site: 'example.com',
        publishedAt: '2026-03-01T00:00:00Z',
      },
      {
        url: 'http://news.example.org/a',
        title: 'Dara Hartfield joins Example News',
        site: 'news.example.org',
      },
    ]);
  });

  it('drops javascript:, data: and relative URLs', () => {
    expect(
      readWebSources({
        webSources: [
          { url: 'javascript:alert(1)', title: 'x' },
          { url: 'data:text/html,<b>x</b>', title: 'x' },
          { url: '/relative/path', title: 'x' },
          { url: 42, title: 'x' },
          'https://example.com/not-an-object',
        ],
      })
    ).toEqual([]);
  });

  it('drops duplicate URLs and keeps at most three', () => {
    const sources = readWebSources({
      webSources: [
        { url: 'https://a.example.com/', title: 'A' },
        { url: 'https://a.example.com/', title: 'A again' },
        { url: 'https://b.example.com/', title: 'B' },
        { url: 'https://c.example.com/', title: 'C' },
        { url: 'https://d.example.com/', title: 'D' },
      ],
    });
    expect(sources.map((source) => source.title)).toEqual(['A', 'B', 'C']);
  });

  it('falls back to the hostname for a missing, blank or overlong title', () => {
    const sources = readWebSources({
      webSources: [
        { url: 'https://www.one.example.com/' },
        { url: 'https://two.example.com/', title: '   ' },
        { url: 'https://three.example.com/', title: 'x'.repeat(301) },
      ],
    });
    expect(sources.map((source) => source.title)).toEqual([
      'www.one.example.com',
      'two.example.com',
      'three.example.com',
    ]);
    expect(sources[0]?.site).toBe('one.example.com');
  });

  it('drops a publication date that does not parse', () => {
    const [source] = readWebSources({
      webSources: [{ url: 'https://example.com/', title: 'T', publishedAt: 'not a date' }],
    });
    expect(source).toEqual({ url: 'https://example.com/', title: 'T', site: 'example.com' });
  });

  it('reads anything that is not an array as no sources', () => {
    expect(readWebSources(undefined)).toEqual([]);
    expect(readWebSources({})).toEqual([]);
    expect(readWebSources({ webSources: 'https://example.com/' })).toEqual([]);
    expect(readWebSources({ webSources: { url: 'https://example.com/' } })).toEqual([]);
  });

  it('reports dropped entries once per entity, with the id and the count only', () => {
    const metadata = { webSources: [{ url: 'javascript:void(0)' }, { url: 'ftp://x.example' }] };
    readWebSources(metadata, 'ent-report');
    readWebSources(metadata, 'ent-report');
    const calls = vi
      .mocked(logger.debug)
      .mock.calls.filter(([, context]) => context?.entityId === 'ent-report');
    expect(calls).toEqual([
      ['[EntityWebSources] dropped invalid sources', { entityId: 'ent-report', dropped: 2 }],
    ]);
  });
});

describe('readWebSearchedAt', () => {
  it('returns the stored date when it parses, else null', () => {
    expect(readWebSearchedAt({ webSearchedAt: '2026-11-15T08:00:00Z' })).toBe(
      '2026-11-15T08:00:00Z'
    );
    expect(readWebSearchedAt({ webSearchedAt: 'yesterday' })).toBeNull();
    expect(readWebSearchedAt({ webSearchedAt: 1700000000 })).toBeNull();
    expect(readWebSearchedAt(undefined)).toBeNull();
  });
});

describe('WEB_SOURCE_METADATA_KEYS', () => {
  it('names the four keys the web-verified pipeline writes', () => {
    expect([...WEB_SOURCE_METADATA_KEYS]).toEqual([
      'webSources',
      'webSearchedAt',
      'webClassification',
      'webConfidence',
    ]);
  });
});
