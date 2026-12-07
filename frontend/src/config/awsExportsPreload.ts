/**
 * Build-only Vite plugin: preload `/aws-exports.json` from index.html.
 *
 * The app cannot authenticate, and so cannot make its first API call, before it has read
 * its runtime config, and `loadAwsConfig` only starts that read once the entry chunk has
 * downloaded and run. The preload starts it with the HTML instead. `crossorigin` matches
 * the app's same-origin `fetch()` (mode `cors`, credentials `same-origin`), so the browser
 * hands the preloaded response to it. Build only: local dev serves no aws-exports.json,
 * and a preload of a missing file would only log a 404. The app build only, too: a
 * Storybook static build also runs Vite's build with this config's plugins, and serves no
 * aws-exports.json either, so `.storybook/main.ts` drops it (`withoutAwsExportsPreload`).
 */

import type { HtmlTagDescriptor, Plugin, PluginOption } from 'vite';

export const AWS_EXPORTS_PRELOAD_PLUGIN = 'medialake-aws-exports-preload';

export const AWS_EXPORTS_PRELOAD: HtmlTagDescriptor = {
  tag: 'link',
  attrs: { rel: 'preload', href: '/aws-exports.json', as: 'fetch', crossorigin: 'anonymous' },
  injectTo: 'head-prepend',
};

export function awsExportsPreload(): Plugin {
  return {
    name: AWS_EXPORTS_PRELOAD_PLUGIN,
    apply: 'build',
    transformIndexHtml: () => [AWS_EXPORTS_PRELOAD],
  };
}

/**
 * `plugins` flattened, without {@link awsExportsPreload}. Every other entry, including a
 * promise or a falsy placeholder, is kept in order.
 */
export function withoutAwsExportsPreload(plugins: PluginOption[] | undefined): PluginOption[] {
  const kept: PluginOption[] = [];
  const visit = (option: PluginOption): void => {
    if (Array.isArray(option)) {
      option.forEach(visit);
      return;
    }
    if (option && typeof option === 'object' && 'name' in option) {
      if (option.name === AWS_EXPORTS_PRELOAD_PLUGIN) return;
    }
    kept.push(option);
  };
  (plugins ?? []).forEach(visit);
  return kept;
}
