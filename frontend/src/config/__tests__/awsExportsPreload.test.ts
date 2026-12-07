/**
 * The build preloads /aws-exports.json from index.html so the runtime config read starts
 * with the HTML, and `loadAwsConfig`'s first read is one the preload can answer.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { HtmlTagDescriptor, Plugin } from 'vite';
import {
  AWS_EXPORTS_PRELOAD,
  AWS_EXPORTS_PRELOAD_PLUGIN,
  awsExportsPreload,
  withoutAwsExportsPreload,
} from '../awsExportsPreload';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

describe('awsExportsPreload', () => {
  it('injects one fetch preload at the top of <head>, in builds only', () => {
    const plugin = awsExportsPreload();
    expect(plugin.apply).toBe('build');

    const transform = plugin.transformIndexHtml as unknown as () => HtmlTagDescriptor[];
    const tags = transform();

    expect(tags).toEqual([AWS_EXPORTS_PRELOAD]);
    expect(AWS_EXPORTS_PRELOAD).toMatchObject({
      tag: 'link',
      injectTo: 'head-prepend',
      attrs: { rel: 'preload', href: '/aws-exports.json', as: 'fetch', crossorigin: 'anonymous' },
    });
  });
});

describe('withoutAwsExportsPreload (the Storybook build)', () => {
  const plugin = (name: string): Plugin => ({ name });

  it('drops the preload from a flat plugin list and keeps the rest in order', () => {
    const react = plugin('react');
    const tailwind = plugin('tailwind');
    expect(awsExportsPreload().name).toBe(AWS_EXPORTS_PRELOAD_PLUGIN);
    expect(withoutAwsExportsPreload([react, awsExportsPreload(), tailwind])).toEqual([
      react,
      tailwind,
    ]);
  });

  it('drops it from nested arrays and keeps promises and placeholders', () => {
    const react = plugin('react');
    const later = Promise.resolve(plugin('later'));
    const result = withoutAwsExportsPreload([[react, [awsExportsPreload()]], false, later]);
    expect(result).toEqual([react, false, later]);
  });

  it('answers an empty list for no plugins', () => {
    expect(withoutAwsExportsPreload(undefined)).toEqual([]);
  });
});

describe('loadAwsConfig first read', () => {
  it('uses the default cache mode (so the preload can answer it), and re-reads a non-2xx with no-cache', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response('denied', { status: 403 }))
      .mockResolvedValueOnce(new Response('<!doctype html>', { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);
    const { loadAwsConfig } = await import('../awsConfig');

    await loadAwsConfig().catch(() => undefined);

    expect(fetchMock.mock.calls[0]).toEqual(['/aws-exports.json']);
    expect(fetchMock.mock.calls[1]).toEqual(['/aws-exports.json', { cache: 'no-cache' }]);
  });
});
