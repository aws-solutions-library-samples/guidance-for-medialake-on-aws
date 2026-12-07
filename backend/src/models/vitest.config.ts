import { defineConfig } from 'vitest/config';

export default defineConfig({
    test: {
        include: ['__tests__/**/*.test.ts'],
        // Points `infra/safe-fetch.ts` at the (stubbable) global fetch and a fake
        // resolver, so no unit test resolves DNS or opens a socket. See the file.
        setupFiles: ['__tests__/setup/safe-fetch.ts'],
    },
});
