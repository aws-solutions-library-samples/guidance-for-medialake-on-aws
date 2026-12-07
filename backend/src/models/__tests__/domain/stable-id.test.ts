/**
 * Tests for domain/stable-id — the alias id derived from a display name.
 *
 * The id is what templates, pipeline nodes and agents reference, so the contract
 * under test is determinism (same name → same id), grammar (always a valid model
 * id), and collision handling (suffix, never a different base).
 */
import { describe, it, expect } from 'vitest';
import { MODEL_ID_MAX_LENGTH, deriveModelId, slugifyModelId } from '../../domain/stable-id.js';

const modelIdPattern = /^[a-z0-9-]{1,64}$/;

describe('slugifyModelId', () => {
    it('lowercases and hyphenates a display name', () => {
        expect(slugifyModelId('Fast Chat')).toBe('fast-chat');
        expect(slugifyModelId('Claude 3.5 Sonnet (default)')).toBe('claude-3-5-sonnet-default');
    });

    it('collapses runs and trims edge hyphens', () => {
        expect(slugifyModelId('  --Vision__Router!!  ')).toBe('vision-router');
    });

    it('falls back when nothing is slug-able', () => {
        expect(slugifyModelId('★★★')).toBe('alias');
        expect(slugifyModelId('')).toBe('alias');
    });

    it('always satisfies the model-id grammar', () => {
        const samples = ['Fast Chat', 'x'.repeat(300), 'émoji 🚀 name', '---', 'A-B--C', 'UPPER'];
        for (const sample of samples) {
            const slug = slugifyModelId(sample);
            expect(slug).toMatch(modelIdPattern);
            expect(slug.length).toBeLessThanOrEqual(MODEL_ID_MAX_LENGTH);
        }
    });
});

describe('deriveModelId', () => {
    it('returns the bare slug when free', async () => {
        expect(await deriveModelId('Fast Chat', async () => false)).toBe('fast-chat');
    });

    it('suffixes until free, keeping the base so the handle stays predictable', async () => {
        const taken = new Set(['fast-chat', 'fast-chat-2']);
        expect(await deriveModelId('Fast Chat', async (c) => taken.has(c))).toBe('fast-chat-3');
    });

    it('keeps a suffixed id within the length limit', async () => {
        const long = 'k'.repeat(200);
        const base = slugifyModelId(long);
        const id = await deriveModelId(long, async (c) => c === base);
        expect(id.length).toBeLessThanOrEqual(MODEL_ID_MAX_LENGTH);
        expect(id.endsWith('-2')).toBe(true);
        expect(id).toMatch(modelIdPattern);
    });
});
