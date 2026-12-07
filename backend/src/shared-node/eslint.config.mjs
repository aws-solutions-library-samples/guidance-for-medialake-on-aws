// Shared ESLint flat config for the @medialake/shared-node workspace.
//
// Every package here declared `lint: eslint src/` with no eslint dependency
// or config anywhere in the workspace, so `make lint`'s Node step could never
// run. This config is intentionally lean: typescript-eslint recommended,
// tests included, build output ignored.

import tseslint from 'typescript-eslint';

export default tseslint.config(
  { ignores: ['**/dist/**', '**/node_modules/**', '**/*.d.ts'] },
  ...tseslint.configs.recommended,
  {
    rules: {
      // Lambda-layer code logs through its own abstractions; `any` at AWS SDK
      // boundaries is normal in these clients. Keep the gate meaningful but
      // not a rewrite mandate.
      '@typescript-eslint/no-explicit-any': 'off',
      '@typescript-eslint/no-unused-vars': [
        'error',
        { argsIgnorePattern: '^_', varsIgnorePattern: '^_' },
      ],
    },
  }
);
