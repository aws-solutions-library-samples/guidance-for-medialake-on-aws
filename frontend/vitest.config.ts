import { defineConfig } from 'vitest/config'
import path from 'path'

export default defineConfig({
  resolve: {
    alias: {
      // The five Spaces SDK entry points, exactly: no other subpath resolves.
      '@medialake/spaces-sdk/ui': path.resolve(__dirname, './src/spaces-sdk/ui'),
      '@medialake/spaces-sdk/media': path.resolve(__dirname, './src/spaces-sdk/media'),
      '@medialake/spaces-sdk/data': path.resolve(__dirname, './src/spaces-sdk/data'),
      '@medialake/spaces-sdk/shell': path.resolve(__dirname, './src/spaces-sdk/shell'),
      '@medialake/spaces-sdk/agents': path.resolve(__dirname, './src/spaces-sdk/agents'),
      '@': path.resolve(__dirname, './src'),
      '@workflow': path.resolve(__dirname, './src/features/workflow-canvas'),
      '@byomakase/omakase-player/dist/omakase-player.css': path.resolve(
        __dirname,
        './src/test/stubs/omakase-player.css'
      ),
      '@byomakase/omakase-player': path.resolve(
        __dirname,
        './src/test/stubs/omakasePlayer.ts'
      ),
    },
  },
  test: {
    // The app's own tests live under src/. `visual/unit` holds the unit tests of the visual
    // harness's helpers; that folder is absent from the public tree, so its glob matches nothing.
    dir: '.',
    include: ['src/**/*.{test,spec}.?(c|m)[jt]s?(x)', 'visual/unit/**/*.test.ts'],
    watch: false,
    globals: true,
    // A FIXED, non-UTC timezone for every suite.
    //
    // `formatDate(v)` is `Intl.format(new Date(v))`, and `new Date('2024-05-01')` is
    // midnight UTC formatted locally — so a date-only value renders the previous day
    // west of Greenwich and the correct day east of it. Without a pin, whether a suite
    // can tell a guarded implementation from an unguarded one depends on the machine
    // running it: the date-only guard was discriminated on a
    // `America/Los_Angeles` laptop and green under `TZ=UTC` with the fix removed. And
    // CI runs this suite as the `test:frontend` job in `.gitlab-ci.yml` (`make
    // test-frontend`), but developers also run it locally, so the zone must not
    // depend on the machine.
    //
    // `America/New_York` rather than UTC: a negative offset is what makes the whole
    // `formatDate`-meets-a-date-only-value class discriminating, and DST transitions in
    // that zone are the ordinary case a date suite should be honest about.
    env: { TZ: 'America/New_York' },
    environment: 'jsdom',
    environmentOptions: {
      jsdom: {
        url: 'http://localhost:3000',
      },
    },
    // Copies the Spaces from extensions/spaces/ into src/spaces/ (generated, git-ignored).
    globalSetup: ['./src/test/globalSetup.ts'],
    setupFiles: ['./src/test/setup.ts'],
    // Per-test and per-hook ceilings. The 5 s default is a hang detector, not a speed
    // target: the userEvent-heavy dialog tests take ~2 s alone but 5.2 s on a loaded CI
    // runner (the CI suite runs in 4 shards of 2 workers each, sharing the runner's
    // CPUs), and one of them timed out on a green-on-retry run. 15 s still fails a real
    // hang quickly and stops load from turning a slow-but-correct test red.
    testTimeout: 15_000,
    hookTimeout: 15_000,
    exclude: [
      '**/node_modules/**',
      '**/dist/**',
      '**/coverage/**',
      '**/e2e/**',
      '**/cdk.out/**',
      '**/storybook-static/**',
    ],
    css: false,
    isolate: true,
    // Forks (Vitest 4 default): on macOS a leaky worker's memory is reclaimed
    // by the OS when the process exits, so heap can't creep across files the
    // way it does with a long-lived thread pool.
    pool: 'forks',
    // 50% of cores (7 on a 14-core host). CLI scripts also pass --maxWorkers;
    // this is the default for a bare `vitest` invocation (e.g. an agent
    // running the binary directly), so it must be bounded here too.
    maxWorkers: '50%',
    // Hard heap ceiling PER worker fork (Vitest 4 moved this top-level, out of
    // poolOptions). 7 workers x ~1.5GB = ~10.5GB worst case, well under 48GB,
    // so a runaway property test OOMs its own fork instead of dragging the
    // whole machine into swap.
    execArgv: ['--max-old-space-size=1536'],
    bail: 1,
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      exclude: [
        'node_modules/',
        'src/test/',
        '**/*.d.ts',
        '**/*.config.*',
        '**/mockData/**',
        'src/main.tsx',
        'src/routeTree.gen.ts',
        '**/*.stories.tsx',
      ],
      thresholds: {
        lines: 80,
        functions: 80,
        branches: 80,
        statements: 80,
      },
    },
  },
})
