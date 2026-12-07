/**
 * prompt-snapshot — what an invocation records about the prompt it sent.
 *
 * Locks the three properties that make the snapshot safe to persist next to usage
 * figures: no credentials, bounded size, and a hash that survives truncation.
 */

import { describe, it, expect } from 'vitest';
import {
    snapshotCompiledPrompt,
    stripUrlCredentials,
    SNAPSHOT_TEXT_BUDGET,
    TRUNCATION_MARKER,
} from '../../domain/prompt-snapshot';
import type { IntermediateRepresentation } from '../../domain/prompt-ir';

const ir = (over: Partial<IntermediateRepresentation> = {}): IntermediateRepresentation =>
    ({
        messages: [
            { role: 'system', parts: [{ type: 'text', text: 'Extract topics.' }] },
            {
                role: 'user',
                parts: [
                    { type: 'text', text: 'Describe this.' },
                    {
                        type: 'media',
                        mediaUrl:
                            'https://cdn.example.com/media/proxy/a/rep-1/v1/p.webp?X-Amz-Signature=deadbeef&X-Amz-Expires=900',
                        mediaType: 'image',
                    },
                ],
            },
        ],
        entityAnchors: [],
        estimatedTokens: 2200,
        ...over,
    }) as IntermediateRepresentation;

describe('stripUrlCredentials', () => {
    it('drops a presigned query string but keeps the object path', () => {
        expect(
            stripUrlCredentials('https://x/media/proxy/a/rep-1/v1/p.webp?X-Amz-Signature=abc'),
        ).toBe('https://x/media/proxy/a/rep-1/v1/p.webp');
    });

    it('leaves an unsigned url alone', () => {
        expect(stripUrlCredentials('s3://bucket/key.png')).toBe('s3://bucket/key.png');
    });
});

describe('snapshotCompiledPrompt', () => {
    it('keeps the rendered text of every message', () => {
        const snap = snapshotCompiledPrompt(ir());
        expect(snap.messages).toHaveLength(2);
        expect(snap.messages[0].parts[0].text).toBe('Extract topics.');
        expect(snap.messages[1].parts[0].text).toBe('Describe this.');
        expect(snap.estimatedTokens).toBe(2200);
        expect(snap.truncated).toBe(false);
    });

    it('records which object was sent without a usable presigned grant', () => {
        const media = snapshotCompiledPrompt(ir()).messages[1].parts[1];
        expect(media.mediaUrl).toBe('https://cdn.example.com/media/proxy/a/rep-1/v1/p.webp');
        expect(media.mediaUrl).not.toContain('X-Amz-Signature');
        expect(media.mediaType).toBe('image');
    });

    it('truncates past the budget and says so, keeping the earliest parts whole', () => {
        const snap = snapshotCompiledPrompt(
            ir({
                messages: [
                    { role: 'system', parts: [{ type: 'text', text: 'keep me' }] },
                    { role: 'user', parts: [{ type: 'text', text: 'x'.repeat(50) }] },
                ],
            } as Partial<IntermediateRepresentation>),
            20,
        );
        expect(snap.truncated).toBe(true);
        expect(snap.messages[0].parts[0].text).toBe('keep me');
        expect(snap.messages[1].parts[0].text).toContain(TRUNCATION_MARKER);
        expect(snap.messages[1].parts[0].text!.length).toBeLessThan(50);
    });

    it('hashes the full prompt, so a truncated copy still identifies what ran', () => {
        const full = snapshotCompiledPrompt(ir());
        const clipped = snapshotCompiledPrompt(ir(), 5);
        expect(clipped.truncated).toBe(true);
        expect(clipped.hash).toBe(full.hash);
    });

    it('gives different prompts different hashes', () => {
        const a = snapshotCompiledPrompt(ir());
        const b = snapshotCompiledPrompt(
            ir({
                messages: [{ role: 'system', parts: [{ type: 'text', text: 'Something else.' }] }],
            } as Partial<IntermediateRepresentation>),
        );
        expect(a.hash).not.toBe(b.hash);
    });

    it('survives an empty IR', () => {
        const snap = snapshotCompiledPrompt({
            messages: [],
            entityAnchors: [],
            estimatedTokens: 0,
        } as IntermediateRepresentation);
        expect(snap.messages).toEqual([]);
        expect(snap.truncated).toBe(false);
        expect(snap.hash).toHaveLength(64);
    });

    it('defaults to a budget that fits a DynamoDB item', () => {
        expect(SNAPSHOT_TEXT_BUDGET).toBeLessThan(400_000);
    });
});

describe('snapshotCompiledPrompt with segment definitions', () => {
    const definitions = [
        {
            name: 'news_story',
            prompt: 'Split into stories.',
            fields: {
                headline: { type: 'string', description: 'A ticker headline.' },
                storyType: { type: 'string', enum: ['report', 'live_shot'], description: 'The format.' },
            },
        },
    ];

    it('records the definitions that were the request, fields in the order sent', () => {
        const snapshot = snapshotCompiledPrompt(ir(), SNAPSHOT_TEXT_BUDGET, definitions);
        expect(snapshot.segmentDefinitions).toEqual(definitions);
        expect(Object.keys(snapshot.segmentDefinitions![0].fields)).toEqual(['headline', 'storyType']);
        expect(snapshot.truncated).toBe(false);
    });

    it('hashes the definitions, and leaves a message-only digest unchanged', () => {
        const plain = snapshotCompiledPrompt(ir());
        const withDefinitions = snapshotCompiledPrompt(ir(), SNAPSHOT_TEXT_BUDGET, definitions);
        expect(snapshotCompiledPrompt(ir(), SNAPSHOT_TEXT_BUDGET, []).hash).toBe(plain.hash);
        expect(withDefinitions.hash).not.toBe(plain.hash);
    });

    it('cuts definition prose to the budget but never a vocabulary', () => {
        const budget = 'Extract topics.Describe this.'.length + 10;
        const snapshot = snapshotCompiledPrompt(ir(), budget, definitions);
        expect(snapshot.truncated).toBe(true);
        const fields = snapshot.segmentDefinitions![0].fields as Record<string, Record<string, unknown>>;
        expect(fields.storyType.enum).toEqual(['report', 'live_shot']);
        expect(String(fields.storyType.description)).toContain(TRUNCATION_MARKER);
        // The caller's definitions are not mutated.
        expect(definitions[0].prompt).toBe('Split into stories.');
    });
});
