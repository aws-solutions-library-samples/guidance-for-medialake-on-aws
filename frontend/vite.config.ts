import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import tsconfigPaths from 'vite-tsconfig-paths'
import { tanstackRouter } from '@tanstack/router-plugin/vite'
import { awsExportsPreload } from './src/config/awsExportsPreload'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const isStorybook = process.env.STORYBOOK === 'true'

  return {
    plugins: [
      tanstackRouter({
        target: 'react',
        autoCodeSplitting: true,
      }),
      tsconfigPaths(),
      tailwindcss(),
      awsExportsPreload(),
      react({
        babel: isStorybook
          ? undefined
          : {
            plugins: ['babel-plugin-react-compiler'],
          },
      }),
    ],
    resolve: {
      alias: [
        // The five Spaces SDK entry points, exactly: no other subpath resolves.
        { find: /^@medialake\/spaces-sdk\/(ui|media|data|shell|agents)$/, replacement: '/src/spaces-sdk/$1' },
        { find: '@', replacement: '/src' },
        { find: '@workflow', replacement: '/src/features/workflow-canvas' },
      ],
    },
    server: {
      proxy: {
        ...(env.VITE_DEV_API_TARGET
          ? {
            '/v1': {
              target: env.VITE_DEV_API_TARGET.replace(/\/v1\/?$/, ''),
              changeOrigin: true,
              secure: true,
              rewrite: (path) => path,
            },
          }
          : {}),
        ...(env.VITE_DEV_MEDIA_TARGET
          ? {
            '/media': {
              target: env.VITE_DEV_MEDIA_TARGET.replace(/\/$/, ''),
              changeOrigin: true,
              secure: true,
              rewrite: (path) => path,
            },
          }
          : {}),
      },
    },
    build: {
      chunkSizeWarningLimit: 1500,
      minify: 'esbuild',
      target: 'es2020',
      rollupOptions: {
        maxParallelFileOps: 4,
        onwarn(warning, warn) {
          if (warning.code === 'MODULE_LEVEL_DIRECTIVE') return
          warn(warning)
        },
        output: {
          // Merge chunks below ~20 KB into their importers where Rollup can prove
          // it safe. Measured on the home route (compiled build): 509 -> 347
          // chunks, 170 -> 140 JS requests, bytes unchanged; the vendor
          // isolations below are untouched by it.
          experimentalMinChunkSize: 20_000,
          manualChunks(id) {
            // Vite's dynamic-import preload helper must not be left for Rollup
            // to place: Babylon uses `import()` internally, so the helper is a
            // dependency of the Babylon manual chunk and Rollup folded it INTO
            // vendor-babylon. Every route chunk (and the entry) needs the
            // helper, so every page load then statically imported — and
            // evaluated — the whole 3D engine. Pin it to its own tiny chunk.
            if (id.includes('vite/preload-helper')) return 'preload-helper'
            if (id.includes('node_modules/@babylonjs/')) return 'vendor-babylon'
            if (id.includes('node_modules/@byomakase/')) return 'vendor-omakase'
            if (id.includes('node_modules/pdfjs-dist/')) return 'vendor-pdfjs'
          },
        },
      },
    },
  }
})
