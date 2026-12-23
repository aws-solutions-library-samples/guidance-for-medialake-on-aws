/**
 * Unit tests for domain/prompt-snapshot.ts — the full, credential-stripped, hashed
 * snapshot of what an invocation sent.
 *
 */

import { describe, it, expect } from 'vitest';
import { snapshotCompiledPrompt, stripUrlCredentials } from '../../domain/prompt-snapshot';
import type { ResolvedIr } from '../../domain/ir-translator';

const SIGNED = 'https://cdn.example.com/assets/a1/frame.png?X-Amz-Signature=abc&X-Amz-Expires=300';

function ir(parts: ResolvedIr['messages'][number]['parts']): ResolvedIr {
    return { messages: [{ role: 'user', parts }] };
}

describe('stripUrlCredentials', () => {
    it('drops a presigned query string but keeps the object path', () => {
        expect(stripUrlCredentials(SIGNED)).toBe('https://cdn.example.com/assets/a1/frame.png');
    });

    it('leaves an unsigned url alone', () => {
        expect(stripUrlCredentials('https://x/y.png')).toBe('https://x/y.png');
    });
});

describe('snapshotCompiledPrompt', () => {
    it('keeps the rendered text of every message, with boundaries', () => {
        const snap = snapshotCompiledPrompt(
            { messages: [{ role: 'system', parts: [{ type: 'text', text: 'Rules', cacheBoundary: true }] }, { role: 'user', parts: [{ type: 'text', text: 'Go' }] }] },
            12,
        );
        expect(snap.messages).toEqual([
            { role: 'system', parts: [{ type: 'text', text: 'Rules', cacheBoundary: true }] },
            { role: 'user', parts: [{ type: 'text', text: 'Go' }] },
        ]);
        expect(snap.estimatedTokens).toBe(12);
    });

    it('records the asset reference and the object sent, never the grant', () => {
        const snap = snapshotCompiledPrompt(
            ir([{ type: 'image', name: 'photo', purpose: 'subject', ref: { kind: 'asset', assetId: 'a1', accepts: 'proxy' }, url: SIGNED }]),
            0,
        );
        expect(snap.messages[0].parts[0]).toEqual({
            type: 'image',
            name: 'photo',
            purpose: 'subject',
            assetId: 'a1',
            accepts: 'proxy',
            mediaUrl: 'https://cdn.example.com/assets/a1/frame.png',
        });
        expect(JSON.stringify(snap)).not.toContain('X-Amz-Signature');
    });

    it('records library and resource references', () => {
        const snap = snapshotCompiledPrompt(
            ir([
                { type: 'voice', name: 'v', url: null, library: { collectionId: 'col', kind: 'voice' } },
                { type: 'voice', name: 'w', url: null, resourceId: 'el-123' },
            ]),
            0,
        );
        expect(snap.messages[0].parts).toEqual([
            { type: 'voice', name: 'v', libraryCollectionId: 'col' },
            { type: 'voice', name: 'w', resourceId: 'el-123' },
        ]);
    });

    it('never truncates', () => {
        const text = 'x'.repeat(200_000);
        const snap = snapshotCompiledPrompt(ir([{ type: 'text', text }]), 50_000);
        expect(snap.messages[0].parts[0].text).toHaveLength(200_000);
        expect('truncated' in snap).toBe(false);
    });

    it('gives different prompts different hashes and the same prompt the same hash', () => {
        const a = snapshotCompiledPrompt(ir([{ type: 'text', text: 'one' }]), 1);
        const b = snapshotCompiledPrompt(ir([{ type: 'text', text: 'two' }]), 1);
        expect(a.hash).not.toBe(b.hash);
        expect(snapshotCompiledPrompt(ir([{ type: 'text', text: 'one' }]), 1).hash).toBe(a.hash);
    });

    it('records the definitions that were the request, fields in the order sent, and hashes them', () => {
        const definitions = [
            { name: 'story', prompt: 'Stories.', fields: { headline: { type: 'string' }, tone: { type: 'string', enum: ['a', 'b'] } }, timeRanges: [] },
        ];
        const snap = snapshotCompiledPrompt({ messages: [] }, 0, definitions);
        expect(snap.segmentDefinitions).toEqual([{ name: 'story', prompt: 'Stories.', fields: definitions[0].fields }]);
        expect(Object.keys(snap.segmentDefinitions![0].fields)).toEqual(['headline', 'tone']);
        expect(snap.hash).not.toBe(snapshotCompiledPrompt({ messages: [] }, 0).hash);
    });

    it('survives an empty IR', () => {
        expect(snapshotCompiledPrompt({ messages: [] }, 0)).toMatchObject({ messages: [], estimatedTokens: 0 });
    });
});
