/**
 * Unit tests for domain/validation.ts — Business rule validators.
 *
 * Tests model ID format, temperature range, maxTokens range,
 * provider type validation, status lifecycle transitions, and
 * route priority uniqueness.
 *
 */

import { describe, it, expect } from 'vitest';
import {
    validateModelId,
    validateTemperature,
    validateMaxTokens,
    validateProviderType,
    validateStatusTransition,
    validateRoutePriorities,
} from '../domain/validation.js';
import { TestModelRequestSchema } from '../api/models.js';
import type { ModelStatus } from '../domain/models.js';

describe('validateModelId', () => {
    it('accepts valid lowercase alphanumeric with hyphens', () => {
        expect(validateModelId('media-analysis-default').valid).toBe(true);
        expect(validateModelId('claude-3-5-sonnet').valid).toBe(true);
        expect(validateModelId('a').valid).toBe(true);
        expect(validateModelId('a'.repeat(64)).valid).toBe(true);
    });

    it('rejects empty string', () => {
        const result = validateModelId('');
        expect(result.valid).toBe(false);
        expect(result.errors[0].field).toBe('model.modelId');
    });

    it('rejects uppercase characters', () => {
        expect(validateModelId('MyModel').valid).toBe(false);
    });

    it('rejects special characters', () => {
        expect(validateModelId('model_name').valid).toBe(false);
        expect(validateModelId('model.name').valid).toBe(false);
        expect(validateModelId('model name').valid).toBe(false);
    });

    it('rejects IDs longer than 64 characters', () => {
        expect(validateModelId('a'.repeat(65)).valid).toBe(false);
    });
});

describe('validateTemperature', () => {
    it('accepts values within [0.0, 2.0]', () => {
        expect(validateTemperature(0).valid).toBe(true);
        expect(validateTemperature(0.5).valid).toBe(true);
        expect(validateTemperature(1.0).valid).toBe(true);
        expect(validateTemperature(2.0).valid).toBe(true);
    });

    it('rejects negative values', () => {
        const result = validateTemperature(-0.1);
        expect(result.valid).toBe(false);
        expect(result.errors[0].field).toBe('temperature');
    });

    it('rejects values above 2.0', () => {
        expect(validateTemperature(2.1).valid).toBe(false);
    });

    it('rejects NaN', () => {
        expect(validateTemperature(NaN).valid).toBe(false);
    });
});

describe('validateMaxTokens', () => {
    it('accepts values within [1, 1000000]', () => {
        expect(validateMaxTokens(1).valid).toBe(true);
        expect(validateMaxTokens(1000).valid).toBe(true);
        expect(validateMaxTokens(1_000_000).valid).toBe(true);
    });

    it('rejects zero', () => {
        expect(validateMaxTokens(0).valid).toBe(false);
    });

    it('rejects negative values', () => {
        expect(validateMaxTokens(-1).valid).toBe(false);
    });

    it('rejects values above 1,000,000', () => {
        expect(validateMaxTokens(1_000_001).valid).toBe(false);
    });

    it('rejects non-integer values', () => {
        const result = validateMaxTokens(1.5);
        expect(result.valid).toBe(false);
        expect(result.errors[0].message).toContain('integer');
    });

    it('rejects NaN', () => {
        expect(validateMaxTokens(NaN).valid).toBe(false);
    });
});

describe('validateProviderType', () => {
    it('accepts supported V1 provider types', () => {
        expect(validateProviderType('bedrock').valid).toBe(true);
        expect(validateProviderType('fireworks').valid).toBe(true);
        expect(validateProviderType('custom').valid).toBe(true);
        expect(validateProviderType('internal').valid).toBe(true);
    });

    it('accepts fal as a valid provider type', () => {
        const result = validateProviderType('fal');
        expect(result.valid).toBe(true);
    });

    it('accepts audioshake, and the API schema agrees', () => {
        // The two lists drifted once before; a provider one accepts and the other
        // rejects fails with no typecheck error.
        expect(validateProviderType('audioshake').valid).toBe(true);
        expect(
            TestModelRequestSchema.safeParse({ providerId: 'audioshake', providerModelId: 'vocals' }).success,
        ).toBe(true);
    });

    it('rejects unknown provider types', () => {
        expect(validateProviderType('openai').valid).toBe(false);
        expect(validateProviderType('').valid).toBe(false);
    });
});

describe('validateStatusTransition', () => {
    it('allows same-status transitions (no-op)', () => {
        const statuses: ModelStatus[] = ['active', 'preview', 'deprecated', 'removed'];
        for (const s of statuses) {
            expect(validateStatusTransition(s, s)).toBe(true);
        }
    });

    it('allows forward transitions: active → preview → deprecated → removed', () => {
        expect(validateStatusTransition('active', 'preview')).toBe(true);
        expect(validateStatusTransition('active', 'deprecated')).toBe(true);
        expect(validateStatusTransition('active', 'removed')).toBe(true);
        expect(validateStatusTransition('preview', 'deprecated')).toBe(true);
        expect(validateStatusTransition('preview', 'removed')).toBe(true);
        expect(validateStatusTransition('deprecated', 'removed')).toBe(true);
    });

    it('rejects backward transitions', () => {
        expect(validateStatusTransition('removed', 'deprecated')).toBe(false);
        expect(validateStatusTransition('removed', 'preview')).toBe(false);
        expect(validateStatusTransition('removed', 'active')).toBe(false);
        expect(validateStatusTransition('deprecated', 'preview')).toBe(false);
        expect(validateStatusTransition('deprecated', 'active')).toBe(false);
        expect(validateStatusTransition('preview', 'active')).toBe(false);
    });
});

describe('validateRoutePriorities', () => {
    it('returns empty array for unique priorities', () => {
        expect(validateRoutePriorities([1, 2, 3])).toEqual([]);
    });

    it('returns duplicate priority values', () => {
        expect(validateRoutePriorities([1, 2, 2, 3])).toEqual([2]);
    });

    it('handles empty array', () => {
        expect(validateRoutePriorities([])).toEqual([]);
    });
});
