/**
 * Unit tests for domain/ir-translator.ts — resolved IR → AI SDK messages, cache
 * boundaries, media resolution and flattening.
 *
 */

import { describe, it, expect } from 'vitest';
import { buildDestinationProfile } from '../../domain/destination-profile.js';
import {
    fetchableMediaUrl,
    flattenIrToPrompt,
    klingInlineToken,
    mimeTypeForUrl,
    pegasusInlineToken,
    resolveIrMedia,
    translateIrToCoreMessages,
    type ResolvedIr,
} from '../../domain/ir-translator.js';
import type { ResolvedModel } from '../../domain/models.js';
import type { IntermediateRepresentation } from '../../domain/prompt-ir.js';

function makeModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'm',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude',
        region: 'us-east-1',
        status: 'active',
        capabilities: ['chat'],
        inputModalities: ['text', 'image'],
        outputModalities: ['text'],
        supportsStreaming: true,
        ...overrides,
    } as ResolvedModel;
}

const bedrock = buildDestinationProfile(makeModel());
const fireworks = buildDestinationProfile(makeModel({ providerId: 'fireworks' }));

const IMG = 'https://assets.example.com/frame.png?X-Amz-Signature=abc';
const VIDEO = 'https://assets.example.com/clip.mp4';

function resolved(messages: ResolvedIr['messages']): ResolvedIr {
    return { messages };
}

describe('resolveIrMedia', () => {
    const ir: IntermediateRepresentation = {
        messages: [
            {
                role: 'user',
                parts: [
                    { type: 'text', text: 'Look' },
                    { type: 'image', name: 'photo', purpose: 'subject', ref: { kind: 'asset', assetId: 'a1', accepts: 'proxy' } },
                    { type: 'video', name: 'clip', purpose: 'source', ref: { kind: 'url', url: VIDEO } },
                ],
            },
        ],
    };

    it('calls the resolver once per media part and keeps order', async () => {
        const seen: string[] = [];
        const out = await resolveIrMedia(ir, async (part) => {
            seen.push(part.name ?? '');
            return part.ref?.kind === 'url' ? part.ref.url! : IMG;
        });
        expect(seen).toEqual(['photo', 'clip']);
        const parts = out.messages[0].parts;
        expect(parts[0]).toEqual({ type: 'text', text: 'Look' });
        expect(parts[1]).toMatchObject({ type: 'image', url: IMG });
        expect(parts[2]).toMatchObject({ type: 'video', url: VIDEO });
    });

    it('turns a resolver failure into an unresolved reason, not a failed run', async () => {
        const out = await resolveIrMedia(ir, async (part) => {
            if (part.name === 'photo') throw new Error('archived');
            return VIDEO;
        });
        expect(out.messages[0].parts[1]).toMatchObject({ url: null, unresolved: 'archived' });
    });
});

describe('translateIrToCoreMessages', () => {
    it('keeps roles and turns resolved media into image and file parts', () => {
        const messages = translateIrToCoreMessages(
            resolved([
                { role: 'system', parts: [{ type: 'text', text: 'Be brief.' }] },
                {
                    role: 'user',
                    parts: [
                        { type: 'text', text: 'Describe' },
                        { type: 'image', name: 'p', purpose: 'context', url: IMG },
                        { type: 'video', name: 'v', purpose: 'context', url: VIDEO },
                    ],
                },
            ]),
            bedrock,
        );
        expect(messages[0]).toEqual({ role: 'system', content: 'Be brief.' });
        const user = messages[1];
        expect(user.role).toBe('user');
        const content = user.content as { type: string; mediaType?: string }[];
        expect(content.map((p) => p.type)).toEqual(['text', 'image', 'file']);
        expect(content[1].mediaType).toBe('image/png');
        expect(content[2].mediaType).toBe('video/mp4');
    });

    it('emits a Bedrock cache point on a boundary when the fit allows it', () => {
        const messages = translateIrToCoreMessages(
            resolved([{ role: 'user', parts: [{ type: 'text', text: 'Fixed', cacheBoundary: true }, { type: 'text', text: 'var' }] }]),
            bedrock,
            { useCacheBoundaries: true },
        );
        const content = messages[0].content as { providerOptions?: unknown }[];
        expect(content[0].providerOptions).toEqual({ bedrock: { cachePoint: { type: 'default' } } });
        expect(content[1].providerOptions).toBeUndefined();
    });

    it('omits cache points when the fit said not to, and on providers without caching', () => {
        const ir = resolved([{ role: 'user', parts: [{ type: 'text', text: 'Fixed', cacheBoundary: true }] }]);
        const off = translateIrToCoreMessages(ir, bedrock, { useCacheBoundaries: false });
        expect((off[0].content as { providerOptions?: unknown }[])[0].providerOptions).toBeUndefined();
        const fw = translateIrToCoreMessages(ir, fireworks, { useCacheBoundaries: true });
        expect((fw[0].content as { providerOptions?: unknown }[])[0].providerOptions).toBeUndefined();
    });

    it('carries a system-message boundary onto the system message', () => {
        const messages = translateIrToCoreMessages(
            resolved([
                { role: 'system', parts: [{ type: 'text', text: 'Rules', cacheBoundary: true }] },
                { role: 'user', parts: [{ type: 'text', text: 'q' }] },
            ]),
            bedrock,
            { useCacheBoundaries: true },
        );
        expect(messages[0]).toMatchObject({ role: 'system', providerOptions: { bedrock: { cachePoint: { type: 'default' } } } });
    });

    it('defers media in a system message into a user message', () => {
        const messages = translateIrToCoreMessages(
            resolved([{ role: 'system', parts: [{ type: 'text', text: 'S' }, { type: 'image', url: IMG }] }]),
            bedrock,
        );
        expect(messages.map((m) => m.role)).toEqual(['system', 'user']);
    });

    it('names an unresolvable or unfetchable media part in text', () => {
        const messages = translateIrToCoreMessages(
            resolved([
                {
                    role: 'user',
                    parts: [
                        { type: 'image', name: 'photo', url: null, unresolved: 'archived' },
                        { type: 'image', name: 'raw', url: 's3://bucket/key.png' },
                    ],
                },
            ]),
            bedrock,
        );
        const content = messages[0].content as { type: string; text?: string }[];
        expect(content[0].text).toMatch(/unresolvable media reference 'photo': archived/);
        expect(content[1].text).toMatch(/fetchable https URL, got 's3'/);
    });

    it('maps tool turns to user and appends the schema instruction', () => {
        const messages = translateIrToCoreMessages(
            resolved([{ role: 'tool', parts: [{ type: 'text', text: 'result' }] }]),
            bedrock,
            { appendSystemInstruction: 'Answer as JSON.' },
        );
        expect(messages.map((m) => m.role)).toEqual(['user', 'system']);
    });

    it('refuses an IR that renders to nothing', () => {
        expect(() => translateIrToCoreMessages(resolved([{ role: 'user', parts: [{ type: 'text', text: '  ' }] }]), bedrock)).toThrow(
            /empty message list/,
        );
    });
});

describe('flattenIrToPrompt', () => {
    it('joins text and lists media with purpose and name', () => {
        const out = flattenIrToPrompt(
            resolved([
                { role: 'user', parts: [{ type: 'text', text: 'Find the car.' }, { type: 'image', name: 'car', purpose: 'reference', url: IMG }] },
            ]),
        );
        expect(out.prompt).toBe('Find the car.');
        expect(out.media).toEqual([
            { url: IMG, mediaClass: 'image', name: 'car', purpose: 'reference', strength: null, controlType: null, library: null, resourceId: null },
        ]);
    });

    it('labels roles only when more than one is present', () => {
        const single = flattenIrToPrompt(resolved([{ role: 'user', parts: [{ type: 'text', text: 'Hi' }] }]));
        expect(single.prompt).toBe('Hi');
        const two = flattenIrToPrompt(
            resolved([
                { role: 'system', parts: [{ type: 'text', text: 'Rules' }] },
                { role: 'user', parts: [{ type: 'text', text: 'Hi' }] },
            ]),
        );
        expect(two.prompt).toBe('System: Rules\n\nUser: Hi');
    });

    it('splices a destination\'s inline token where the author placed the media', () => {
        const ir = resolved([
            {
                role: 'user',
                parts: [
                    { type: 'text', text: 'Find' },
                    { type: 'image', name: 'car', purpose: 'reference', url: IMG },
                    { type: 'text', text: 'in every shot.' },
                ],
            },
        ]);
        expect(flattenIrToPrompt(ir, pegasusInlineToken).prompt).toBe('Find <@car> in every shot.');
        // No renderer: the token is removed and the media attached by purpose, the
        // sentence still reads as one.
        expect(flattenIrToPrompt(ir).prompt).toBe('Find in every shot.');
    });

    it('numbers Kling elements and voices per media class', () => {
        const ir = resolved([
            {
                role: 'user',
                parts: [
                    { type: 'image', name: 'hero', purpose: 'subject', url: IMG },
                    { type: 'text', text: 'and' },
                    { type: 'image', name: 'villain', purpose: 'subject', url: IMG },
                    { type: 'text', text: 'argue; narrated by' },
                    { type: 'audio', name: 'narrator', purpose: 'voice', url: 'https://x/v.mp3' },
                    { type: 'image', name: 'bg', purpose: 'style', url: IMG },
                ],
            },
        ]);
        expect(flattenIrToPrompt(ir, klingInlineToken).prompt).toBe(
            '@Element1 and @Element2 argue; narrated by <<<voice_1>>>',
        );
    });

    it('keeps two adjacent text parts (a cache boundary) as paragraphs', () => {
        const out = flattenIrToPrompt(
            resolved([
                { role: 'user', parts: [{ type: 'text', text: 'Rules.', cacheBoundary: true }, { type: 'text', text: 'Task.' }] },
            ]),
        );
        expect(out.prompt).toBe('Rules.\n\nTask.');
    });

    it('keeps a library part without a URL for the generation translator', () => {
        const out = flattenIrToPrompt(
            resolved([{ role: 'user', parts: [{ type: 'voice', name: 'narrator', url: null, library: { collectionId: 'c', kind: 'voice' } }] }]),
        );
        expect(out.media[0]).toMatchObject({ mediaClass: 'voice', library: { collectionId: 'c', kind: 'voice' } });
    });
});

describe('url helpers', () => {
    it('recognises fetchable schemes', () => {
        expect(fetchableMediaUrl('https://x/y')).not.toBeNull();
        expect(fetchableMediaUrl('data:image/png;base64,AA==')).not.toBeNull();
        expect(fetchableMediaUrl('s3://b/k')).toBeNull();
        expect(fetchableMediaUrl('not a url')).toBeNull();
    });

    it('reads the MIME type from the extension, ignoring the query string', () => {
        expect(mimeTypeForUrl(IMG, 'image')).toBe('image/png');
        expect(mimeTypeForUrl('https://x/y', 'video')).toBe('video/mp4');
    });
});
