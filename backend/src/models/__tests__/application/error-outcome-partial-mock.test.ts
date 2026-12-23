/**
 * The classifier must not depend on the error classes being importable.
 *
 * This is not hypothetical. `__tests__/routes/invoke.test.ts` mocks
 * `infra/prompt-resolver.js` and exports `PromptVariableError` but NOT
 * `PromptVariableError`. Vitest's ESM mocks THROW on access to an export the mock
 * does not define — so if `error-outcome.ts` imported the class in order to use
 * `instanceof`, merely reading the symbol would crash the mapper, and a
 * `typeof x === 'function'` guard could not prevent it because evaluating the
 * operand IS the failure. (The route's old catch block escaped this only by
 * returning on an earlier branch and never reaching the missing one.)
 *
 * Dispatching on `error.name` means the mapper imports none of them, so a
 * partially-mocked module graph cannot affect it. This test pins that property:
 * it mocks the module the same incomplete way and asserts classification still
 * works both for a class the mock omits and for one it defines.
 *
 * Kept in its own file because `vi.mock` is per-module-graph: the sibling suite
 * needs the real modules to assert the mapping itself.
 *
 */

import { describe, it, expect, vi } from 'vitest';

// Deliberately incomplete: no `PromptVariableError`, exactly like the invoke suite.
vi.mock('../../infra/prompt-resolver.js', () => ({
    resolvePrompt: vi.fn(),
    PromptNotFoundError: class PromptNotFoundError extends Error {
        code = 'PROMPT_NOT_FOUND';
        statusCode = 400;
    },
    PromptVariableError: class PromptVariableError extends Error {
        code = 'PROMPT_VARIABLE_ERROR';
        statusCode = 400;
    },
}));

const { toErrorOutcome } = await import('../../application/error-outcome.js');
const { NotFoundError } = await import('../../domain/catalog-resolver.js');

describe('toErrorOutcome with a partially mocked module', () => {
    it('classifies an unrelated error without touching the omitted export', () => {
        const outcome = toErrorOutcome(new Error('kaboom'));
        expect(outcome.recognised).toBe(false);
        expect(outcome.httpStatus).toBe(500);
    });

    it('still classifies a class the mock DOES define', () => {
        const outcome = toErrorOutcome(new NotFoundError('nope'));
        expect(outcome.httpStatus).toBe(404);
        expect(outcome.code).toBe('NOT_FOUND');
    });

    it('classifies the omitted class from a name-alike, since identity is not used', () => {
        // A caller in this module graph literally cannot construct the real
        // `PromptVariableError`. Name-based dispatch still routes it correctly, which
        // is the whole point: the worker must classify a slot failure the same way
        // the route does even when the two run in different bundles.
        const lookalike = Object.assign(new Error('slot missing'), {
            name: 'PromptVariableError',
            code: 'PROMPT_VARIABLE_ERROR',
        });
        const outcome = toErrorOutcome(lookalike);
        expect(outcome.recognised).toBe(true);
        expect(outcome.httpStatus).toBe(400);
        expect(outcome.code).toBe('PROMPT_VARIABLE_ERROR');
    });
});
