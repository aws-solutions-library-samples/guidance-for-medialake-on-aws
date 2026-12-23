import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from '@typescript-eslint/eslint-plugin'
import tsparser from '@typescript-eslint/parser'
import prettier from 'eslint-plugin-prettier'
import prettierConfig from 'eslint-config-prettier'
import i18next from 'eslint-plugin-i18next'
import { fileURLToPath } from 'node:url'
import { SCRIPT_EXTENSIONS, readFirstParty } from './scripts/sync-spaces.mjs'
import spacesBoundary from './eslint-rules/spaces-boundary.js'

/**
 * Ids of the first-party Spaces: the list under `first_party:` in
 * `extensions/spaces/first-party.yaml`, read by the sync step's own reader, so the two cannot
 * disagree. A Space with any other id is a customer Space. A missing file (a build that
 * receives only `frontend/`) leaves the list empty, which is the strict reading.
 */
// The project root for the Space rule: where `src/spaces/<id>` lives.
const PROJECT_ROOT = fileURLToPath(new URL('.', import.meta.url))

function firstPartySpaceIds() {
  const file = fileURLToPath(new URL('../extensions/spaces/first-party.yaml', import.meta.url))
  return [...readFirstParty(file).ids]
}

/**
 * The script kinds the sync step accepts from a customer Space (one list, shared with it), in
 * every letter case: a glob is case-sensitive, and an
 * import of `./x.JS` names the file exactly.
 */
const caseVariants = (word) =>
  [...word].reduce(
    (all, ch) => all.flatMap((head) => [...new Set([head + ch.toLowerCase(), head + ch.toUpperCase()])]),
    ['']
  )
const SPACE_SCRIPT_EXTENSIONS = SCRIPT_EXTENSIONS.flatMap(caseVariants)

/**
 * Raw-vs-token rule (DESIGN spine → Colors: "raw values throughout this spine
 * are the reference render; the semantic-token mapping is the contract").
 *
 * Component code styles with semantic tokens — a Tailwind utility that resolves
 * a CSS variable, or `var(--…)` directly — so a raw `#818cf8` in a component is
 * a value that will not re-theme, will not follow light/dark, and has not been
 * through the contrast matrix. This makes that ship-blocking, matching the
 * `no-console` / `i18next/no-literal-string` precedents in the main block.
 *
 * Two limits, recorded rather than papered over:
 *
 * 1. `.css` files are not linted at all (there is no stylelint in this repo),
 *    so "no raw hex anywhere" is not achievable by lint. `index.css` is where
 *    token FALLBACK values legitimately live, and it is unreachable from here.
 * 2. The rule cannot see color arriving from DATA. A tenant Presentation
 *    Block's identity color is a runtime string applied as an inline style
 *    value — legitimately raw, and correctly invisible to a static rule.
 */
const RAW_COLOR_RULE = [
  'error',
  {
    // #rgb / #rgba / #rrggbb / #rrggbbaa, standalone or embedded in a longer
    // string (`border: 1px solid #334155`). One selector, so a bare hex value
    // reports once rather than twice.
    selector: 'Literal[value=/#(?:[0-9a-fA-F]{3,4}){1,2}\\b/]',
    message:
      'Raw hex color. Use a semantic token (a Tailwind utility such as text-text / bg-surface-bg / text-identity-episode) or var(--…). Raw values do not re-theme and never pass the contrast matrix — see config/theme-tokens.ts for the registry.',
  },
  {
    // The same value spelled as a template literal chunk
    selector: 'TemplateElement[value.raw=/#(?:[0-9a-fA-F]{3,4}){1,2}\\b/]',
    message:
      'Raw hex color in a template literal. Use a semantic token or var(--…) — see config/theme-tokens.ts for the registry.',
  },
  {
    // Functional color notations authored by hand
    selector: 'Literal[value=/(?:rgba?|hsla?)\\(\\s*[\\d.]/]',
    message:
      'Raw rgb()/rgba()/hsl()/hsla() color. Use a semantic token or var(--…); if you need an alpha of a token, add a derived token in config/theme-resolver.ts so the contrast matrix can see it.',
  },
  {
    selector: 'TemplateElement[value.raw=/(?:rgba?|hsla?)\\(\\s*[\\d.]/]',
    message:
      'Raw rgb()/rgba()/hsl()/hsla() color in a template literal. Use a semantic token or var(--…).',
  },
]

export default [
  {
    ignores: [
      'dist',
      'node_modules',
      '.tanstack',
      'coverage',
      'storybook-static',
      'cdk.out',
      'tsconfig.tsbuildinfo',
    ],
  },
  {
    // ESLint ignores every `node_modules` folder unless told otherwise; a Space folder can
    // carry one, and the sync step copies it.
    ignores: ['!src/spaces/**/node_modules/'],
  },
  {
    files: ['src/**/*.{ts,tsx}', '.storybook/**/*.{ts,tsx}', 'vite.config.ts', 'vitest.config.ts'],
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: {
        ...globals.browser,
        ...globals.es2020,
        React: 'readonly',
        NodeJS: 'readonly',
      },
      parser: tsparser,
      parserOptions: {
        ecmaFeatures: {
          jsx: true,
        },
      },
    },
    plugins: {
      '@typescript-eslint': tseslint,
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
      prettier,
      i18next,
    },
    rules: {
      ...js.configs.recommended.rules,
      ...tseslint.configs.recommended.rules,
      ...reactHooks.configs.recommended.rules,
      ...prettierConfig.rules,
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],
      'react-hooks/incompatible-library': 'off',
      'prettier/prettier': 'error',
      'i18next/no-literal-string': [
        'error',
        {
          markupOnly: true,
          ignoreAttribute: [
            'data-testid',
            'data-i18n-skip',
            'className',
            'type',
            'name',
            'id',
            'key',
            'href',
            'src',
            'alt',
            'aria-label',
            'role',
            'tabIndex',
            'style',
          ],
          ignoreComponent: ['Trans'],
        },
      ],
      'no-console': 'error',
      // Toast is a platform capability: app code MUST use the consolidated
      // @/shared/toast API, never a vendor or a legacy/feature-local toast
      // module directly. (The shared/toast module itself is exempted below.)
      'no-restricted-imports': [
        'error',
        {
          paths: [
            {
              name: 'sonner',
              message:
                'Import { toast, Toaster } from "@/shared/toast" instead of sonner directly.',
            },
            {
              name: '@/features/notifications/utils/toast',
              message: 'The feature-local toast was removed. Use "@/shared/toast".',
            },
            {
              name: '@/features/notifications/utils/toastConfig',
              message: 'The feature-local toastConfig was removed. Use "@/shared/toast".',
            },
          ],
          patterns: [
            {
              // React Aria toast primitives are an implementation detail of
              // @/shared/toast; app code must not reach for them directly.
              group: ['**/react-aria-components/**/Toast*', 'react-stately/**/toast/**'],
              message: 'Do not use React Aria toast primitives directly — use "@/shared/toast".',
            },
          ],
        },
      ],
    },
  },
  {
    // Raw-vs-token rule — SCOPED, see RAW_COLOR_RULE above for what and why.
    //
    // Scope rather than repo-wide because a repo-wide run flags 121 pre-existing
    // violations across 24 unrelated files (the animated background effects, the
    // workflow-canvas handle/category color tables, the review annotation
    // palette, the Monaco diff theme, and a scattering of one-offs), 59 of them
    // in `src/shared/components/**` alone. Mass-editing those is out of this
    // story's scope and would bury the change that matters, so the rule starts
    // where the tokens are authored and where the entity-view surfaces are
    // built, and widens as those files are cleaned up. Everything here is clean
    // TODAY, so `pnpm lint` stays at 0 errors.
    //
    // Counts measured with the CURRENT four selectors by broadening the `files`
    // glob below to `src/**/*.{ts,tsx}` and running
    //   pnpm exec eslint --no-cache 'src/**/*.{ts,tsx}' -f json
    // then reverting. `--no-cache` is required: `pnpm lint` runs with `--cache`,
    // which will not re-evaluate a newly added or newly scoped rule.
    files: [
      'src/config/**/*.{ts,tsx}',
      'src/features/entities/**/*.{ts,tsx}',
      'src/features/entity-view-builder/**/*.{ts,tsx}',
    ],
    rules: {
      'no-restricted-syntax': RAW_COLOR_RULE,
    },
  },
  {
    files: ['**/*Context.tsx', '**/contexts/**/*.tsx', '**/index.ts', '**/index.tsx'],
    rules: {
      'react-refresh/only-export-components': 'off',
    },
  },
  {
    files: ['src/test/**/*.{ts,tsx}', '**/*.test.{ts,tsx}', '**/__tests__/**/*.{ts,tsx}'],
    rules: {
      'react-refresh/only-export-components': 'off',
      'no-console': 'off',
      'i18next/no-literal-string': 'off',
      // A contrast gate has to name the values it measures — raw hex IS the
      // subject under test here, not a styling shortcut.
      'no-restricted-syntax': 'off',
    },
  },
  {
    // The shared toast module IS the platform toast implementation — it is the
    // one place allowed to import the underlying React Aria toast primitives.
    files: ['src/shared/toast/**/*.{ts,tsx}'],
    rules: {
      'no-restricted-imports': 'off',
    },
  },
  {
    files: ['**/main.tsx', '**/*.stories.{ts,tsx}', '**/logger.ts'],
    rules: {
      'react-refresh/only-export-components': 'off',
      'no-console': 'off',
      'i18next/no-literal-string': 'off',
      'no-restricted-syntax': 'off',
    },
  },
  {
    files: [
      '**/widgets/**/*.tsx',
      '**/components/**/*Widget.tsx',
      '**/UtilityComponents.tsx',
      '**/Breadcrumb.tsx',
      '**/ConnectorCard.tsx',
      '**/NotificationBell.tsx',
      '**/DataTableProvider.tsx',
      '**/ThemeBackground.tsx',
    ],
    rules: {
      'react-refresh/only-export-components': 'off',
    },
  },
  {
    // Vite/Vitest config files run under Node — grant node globals
    // (process, __dirname) on top of the shared browser-global block.
    files: ['vite.config.ts', 'vitest.config.ts'],
    languageOptions: {
      globals: { ...globals.node },
    },
  },
  {
    // Token-AUTHORING files — the one place raw color values belong, because
    // this is where the semantic tokens are defined. A theme palette, a
    // validated categorical palette and an identity seed table are all literal
    // color data by definition; forbidding hex here would forbid the design
    // system itself. Last block wins in flat config, so this must stay last.
    files: [
      'src/config/themes.ts',
      'src/config/themes-new.ts',
      'src/config/theme-presets.ts',
      // Successor to the deleted lane-palettes.ts: the marker palette seeds are
      // the same kind of literal color data (marker-colors.ts derives from these
      // and holds no hex of its own, so it stays under the rule).
      'src/config/marker-tokens.ts',
      'src/config/theme-resolver.ts',
      'src/config/theme-tokens.ts',
      'src/config/identity-hues.ts',
    ],
    rules: {
      'no-restricted-syntax': 'off',
    },
  },
  // Last on purpose: a later block that switches `no-restricted-syntax` off (main.tsx,
  // stories, tests) must not reach a customer Space and its worker ban.
  {
    // Customer Spaces (the generated copy in src/spaces/<id>/ of every Space not listed in
    // first-party.yaml) reach the application only through the five Spaces SDK entry points,
    // and make no network call of their own (requirements 31 and 32). First-party Spaces may
    // import application feature modules, so they are left out here.
    // Every script kind the bundler loads by a relative import, whatever the file's name: the
    // sync step copies all files of a Space folder, tests and `node_modules` folders included.
    files: [`src/spaces/**/*.{${SPACE_SCRIPT_EXTENSIONS.join(',')}}`],
    ignores: firstPartySpaceIds().map((id) => `src/spaces/${id}/**`),
    languageOptions: {
      parser: tsparser,
      sourceType: 'module',
      ecmaVersion: 'latest',
      parserOptions: { ecmaFeatures: { jsx: true } },
    },
    plugins: { spaces: spacesBoundary },
    // A customer Space cannot switch the rules off with a comment.
    linterOptions: { noInlineConfig: true },
    rules: {
      'spaces/sdk-only': ['error', { root: PROJECT_ROOT }],
      'no-restricted-syntax': [
        'error',
        {
          selector: 'NewExpression[callee.name=/^(Worker|SharedWorker)$/]',
          message: 'A customer Space may not start a worker: it could load code outside the SDK.',
        },
      ],
      'no-restricted-globals': [
        'error',
        ...['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource'].map((name) => ({
          name,
          message: 'A customer Space reaches the API through the client in @medialake/spaces-sdk/data.',
        })),
      ],
      'no-restricted-properties': [
        'error',
        ...['window', 'globalThis', 'self'].flatMap((object) =>
          ['fetch', 'XMLHttpRequest', 'WebSocket', 'EventSource'].map((property) => ({
            object,
            property,
            message: 'A customer Space reaches the API through the client in @medialake/spaces-sdk/data.',
          }))
        ),
        { object: 'navigator', property: 'sendBeacon', message: 'A customer Space makes no network call of its own.' },
      ],
    },
  },
]
