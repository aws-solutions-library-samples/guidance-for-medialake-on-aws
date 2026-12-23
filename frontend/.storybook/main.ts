import type { StorybookConfig } from '@storybook/react-vite';
import path from 'path';
import { withoutAwsExportsPreload } from '../src/config/awsExportsPreload';

// ESM replacement for CJS __dirname — Storybook 10 loads this config as ESM,
// where `__dirname` is not defined (crashed the preview build).
const configDir = import.meta.dirname;

const config: StorybookConfig = {
  stories: ['../src/**/*.mdx', '../src/**/*.stories.@(js|jsx|mjs|ts|tsx)'],
  // addon-themes was registered but unused — theming is driven by the
  // custom globalTypes + ThemeProvider decorator in preview.tsx.
  addons: ['@storybook/addon-a11y'],
  framework: {
    name: '@storybook/react-vite',
    options: {},
  },
  viteFinal: async (config) => {
    // Merge custom configuration into the default config. The app build's aws-exports
    // preload is dropped: a Storybook build serves no aws-exports.json.
    return {
      ...config,
      plugins: withoutAwsExportsPreload(config.plugins),
      resolve: {
        ...config.resolve,
        alias: [
          // The five Spaces SDK entry points, exactly: no other subpath resolves.
          {
            find: /^@medialake\/spaces-sdk\/(ui|media|data|shell|agents)$/,
            replacement: path.resolve(configDir, '../src/spaces-sdk/$1'),
          },
          ...(Array.isArray(config.resolve?.alias)
            ? config.resolve.alias
            : Object.entries(config.resolve?.alias ?? {}).map(([find, replacement]) => ({
                find,
                replacement,
              }))),
          { find: '@', replacement: path.resolve(configDir, '../src') },
        ],
      },
    };
  },
};

export default config;
