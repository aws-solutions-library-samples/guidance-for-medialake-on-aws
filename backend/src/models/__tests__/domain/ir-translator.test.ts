/**
 * Unit tests for domain/ir-translator.ts — IR → wire translation.
 *
 * The regression these guard against is v1's `JSON.stringify(content)`, which
 * turned every media reference into literal JSON text.
 *
 */

import { describe, it, expect } from 'vitest';
import { buildDestinationProfile } from '../../domain/destination-profile.js';
import {
    flattenIrToPrompt,
    mimeTypeForUrl,
    translateIrToCoreMessages,
} from '../../domain/ir-translator.js';
import type { ResolvedModel } from '../../domain/models.js';
import type { IntermediateRepresentation, IrMessage } from '../../domain/prompt-ir.js';

// ── Fixtures ──────────────────────────────────────────────────────────

function makeModel(overrides: Partial<ResolvedModel> = {}): ResolvedModel {
    return {
        modelId: 'claude-sonnet',
        providerId: 'bedrock',
        providerModelId: 'anthropic.claude-3-5-sonnet-20241022-v2:0',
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

function makeIr(messages: IrMessage[], overrides: Partial<IntermediateRepresentation> = {}): IntermediateRepresentation {
    return { messages, entityAnchors: [], estimatedTokens: 0, ...overrides };
}

const IMG = 'https://assets.example.com/frame.png';
const VIDEO = 'https://assets.example.com/clip.mp4';

// ── MIME resolution ───────────────────────────────────────────────────

describe('mimeTypeForUrl', () => {
    it('reads the extension when the URL has one', () => {
        expect(mimeTypeForUrl('https://x/a.png', 'image')).toBe('image/png');
        expect(mimeTypeForUrl('https://x/a.mov', 'video')).toBe('video/quicktime');
        expect(mimeTypeForUrl('https://x/a.flac', 'audio')).toBe('audio/flac');
    });

    it('ignores a presigned query string', () => {
        // Without stripping `?`, every presigned S3 URL would fall through to the
        // class default and a PNG would be announced as image/jpeg.
        expect(
            mimeTypeForUrl('https://b.s3.amazonaws.com/a.png?X-Amz-Signature=abc&x=1', 'image'),
        ).toBe('image/png');
    });

    it('ignores a fragment', () => {
        expect(mimeTypeForUrl('https://x/a.webp#top', 'image')).toBe('image/webp');
    });

    it('falls back to the coarse class default', () => {
        expect(mimeTypeForUrl('https://x/asset', 'image')).toBe('image/jpeg');
        expect(mimeTypeForUrl('https://x/asset', 'video')).toBe('video/mp4');
        expect(mimeTypeForUrl('https://x/asset', 'nonsense')).toBe('application/octet-stream');
    });
});

// ── translateIrToCoreMessages ─────────────────────────────────────────

describe('translateIrToCoreMessages', () => {
    it('maps a text-only prompt to system + user', () => {
        const messages = translateIrToCoreMessages(
            makeIr([
                { role: 'system', parts: [{ type: 'text', text: 'You are terse.' }] },
                { role: 'user', parts: [{ type: 'text', text: 'Summarize this.' }] },
            ]),
            bedrock,
        );

        expect(messages).toHaveLength(2);
        expect(messages[0]).toEqual({ role: 'system', content: 'You are terse.' });
        expect(messages[1]).toEqual({ role: 'user', content: [{ type: 'text', text: 'Summarize this.' }] });
    });

    it('maps an image_ref to a real ImagePart, not stringified JSON', () => {
        const messages = translateIrToCoreMessages(
            makeIr([
                {
                    role: 'user',
                    parts: [
                        { type: 'text', text: 'What is here?' },
                        { type: 'image_ref', mediaUrl: IMG, mediaType: 'image' },
                    ],
                },
            ]),
            bedrock,
        );

        const parts = messages[0].content as { type: string; image?: URL; mimeType?: string }[];
        expect(parts[1].type).toBe('image');
        expect(parts[1].image).toBeInstanceOf(URL);
        expect(String(parts[1].image)).toBe(IMG);
        expect(parts[1].mediaType).toBe('image/png');
    });

    it('maps non-image media to a FilePart carrying a URL, never bytes', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'user', parts: [{ type: 'video_ref', mediaUrl: VIDEO, mediaType: 'video' }] }]),
            bedrock,
        );

        const parts = messages[0].content as { type: string; data?: URL; mimeType?: string }[];
        expect(parts[0].type).toBe('file');
        // A URL, so a 2 GB asset is fetched by the provider rather than
        // base64-inflated through a Lambda response.
        expect(parts[0].data).toBeInstanceOf(URL);
        expect(parts[0].mediaType).toBe('video/mp4');
    });

    it('surfaces an s3:// media URL as visible text rather than sending it', () => {
        // `new URL('s3://b/k')` PARSES — the URL spec accepts any scheme — so a
        // bare try/catch guard would hand Bedrock an unfetchable reference and get
        // an opaque provider error back.
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'user', parts: [{ type: 'image_ref', mediaUrl: 's3://b/k', mediaType: 'image' }] }]),
            bedrock,
        );

        const parts = messages[0].content as { type: string; text?: string }[];
        expect(parts[0].type).toBe('text');
        expect(parts[0].text).toContain('presigned https URL');
        expect(parts[0].text).toContain('s3');
    });

    it('surfaces a malformed media URL as visible text', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'user', parts: [{ type: 'image_ref', mediaUrl: 'not a url', mediaType: 'image' }] }]),
            bedrock,
        );

        const parts = messages[0].content as { type: string; text?: string }[];
        expect(parts[0].text).toContain('unresolvable media reference');
    });

    it('accepts an inline data URL, which needs no fetch', () => {
        const messages = translateIrToCoreMessages(
            makeIr([
                {
                    role: 'user',
                    parts: [
                        { type: 'image_ref', mediaUrl: 'data:image/png;base64,iVBORw0KGgo=', mediaType: 'image' },
                    ],
                },
            ]),
            bedrock,
        );

        expect((messages[0].content as { type: string }[])[0].type).toBe('image');
    });

    it('renders a json_schema part as a readable JSON block', () => {
        const messages = translateIrToCoreMessages(
            makeIr([
                {
                    role: 'user',
                    parts: [
                        {
                            type: 'json_schema',
                            text: 'Match this shape:',
                            jsonSchema: { type: 'object', properties: { a: { type: 'string' } } },
                        },
                    ],
                },
            ]),
            bedrock,
        );

        const parts = messages[0].content as { type: string; text: string }[];
        expect(parts[0].text).toContain('Match this shape:');
        expect(parts[0].text).toContain('"properties"');
    });

    it('attaches a Bedrock cachePoint for a cacheable part', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'user', parts: [{ type: 'text', text: 'Long context', cacheable: true }] }]),
            bedrock,
        );

        const parts = messages[0].content as { providerOptions?: Record<string, unknown> }[];
        expect(parts[0].providerOptions).toEqual({ bedrock: { cachePoint: { type: 'default' } } });
    });

    it('omits provider options entirely on a destination without caching', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'user', parts: [{ type: 'text', text: 'Long context', cacheable: true }] }]),
            fireworks,
        );

        const parts = messages[0].content as { providerOptions?: unknown }[];
        expect(parts[0]).not.toHaveProperty('providerOptions');
    });

    it('prepends entity anchors to the first user message', () => {
        const messages = translateIrToCoreMessages(
            makeIr(
                [
                    { role: 'system', parts: [{ type: 'text', text: 'Find the person.' }] },
                    { role: 'user', parts: [{ type: 'text', text: 'Where is Ada?' }] },
                ],
                {
                    entityAnchors: [
                        { name: 'Ada', mediaType: 'image', mediaUrl: IMG, description: 'red jacket' },
                    ],
                },
            ),
            bedrock,
        );

        // A reference image must be established before the prose that mentions it.
        expect(messages[0].role).toBe('system');
        const parts = messages[1].content as { type: string; text?: string }[];
        expect(parts[0].text).toContain('Ada');
        expect(parts[0].text).toContain('red jacket');
        expect(parts[1].type).toBe('image');
        expect(parts[2].text).toBe('Where is Ada?');
    });

    it('emits anchors alone when there is no user message', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'system', parts: [{ type: 'text', text: 'Describe it.' }] }], {
                entityAnchors: [{ name: 'Ada', mediaType: 'image', mediaUrl: IMG }],
            }),
            bedrock,
        );

        // Dropping media the author explicitly attached would be worse than an
        // extra user turn.
        expect(messages.map((m) => m.role)).toEqual(['system', 'user']);
    });

    it('defers non-text content out of a system segment into a user message', () => {
        // `CoreSystemMessage.content` is `string` in the SDK — no parts array — so
        // an image in a system segment has no representation there.
        const messages = translateIrToCoreMessages(
            makeIr([
                {
                    role: 'system',
                    parts: [
                        { type: 'text', text: 'Compare against the reference.' },
                        { type: 'image_ref', mediaUrl: IMG, mediaType: 'image' },
                    ],
                },
            ]),
            bedrock,
        );

        expect(messages[0]).toEqual({ role: 'system', content: 'Compare against the reference.' });
        expect(messages[1].role).toBe('user');
        expect((messages[1].content as { type: string }[])[0].type).toBe('image');
    });

    it('maps role none and role tool onto user', () => {
        const messages = translateIrToCoreMessages(
            makeIr([
                { role: 'none', parts: [{ type: 'text', text: 'flat' }] },
                { role: 'tool', parts: [{ type: 'text', text: 'result' }] },
            ]),
            bedrock,
        );

        // An unpaired `tool` message needs a toolCallId no rendered prompt can
        // supply, and every provider rejects one without it.
        expect(messages.map((m) => m.role)).toEqual(['user', 'user']);
    });

    it('flattens an assistant turn to text', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'assistant', parts: [{ type: 'text', text: 'Earlier answer.' }] }]),
            bedrock,
        );
        expect(messages[0]).toEqual({ role: 'assistant', content: 'Earlier answer.' });
    });

    it('appends an enforcement instruction as a final system message', () => {
        const messages = translateIrToCoreMessages(
            makeIr([{ role: 'user', parts: [{ type: 'text', text: 'go' }] }]),
            bedrock,
            { appendSystemInstruction: 'Respond as JSON only.' },
        );

        expect(messages[messages.length - 1]).toEqual({
            role: 'system',
            content: 'Respond as JSON only.',
        });
    });

    it('drops empty and whitespace-only text parts', () => {
        const messages = translateIrToCoreMessages(
            makeIr([
                {
                    role: 'user',
                    parts: [
                        { type: 'text', text: '   ' },
                        { type: 'text', text: 'real' },
                    ],
                },
            ]),
            bedrock,
        );
        expect(messages[0].content).toEqual([{ type: 'text', text: 'real' }]);
    });

    it('throws a readable error when the IR renders to nothing', () => {
        // Otherwise this fails deep inside the provider SDK with an opaque error.
        expect(() => translateIrToCoreMessages(makeIr([]), bedrock)).toThrow(
            /empty message list/,
        );
        expect(() =>
            translateIrToCoreMessages(makeIr([{ role: 'user', parts: [] }]), bedrock),
        ).toThrow(/empty message list/);
    });
});

// ── flattenIrToPrompt ─────────────────────────────────────────────────

describe('flattenIrToPrompt', () => {
    it('joins text and collects media separately', () => {
        const result = flattenIrToPrompt(
            makeIr([
                {
                    role: 'user',
                    parts: [
                        { type: 'text', text: 'Describe the action.' },
                        { type: 'video_ref', mediaUrl: VIDEO, mediaType: 'video' },
                    ],
                },
            ]),
        );

        expect(result.prompt).toBe('Describe the action.');
        expect(result.media).toEqual([{ url: VIDEO, mediaClass: 'video' }]);
    });

    it('omits role labels for a single-role prompt', () => {
        // "User:" prefixed onto a single-turn Pegasus prompt reads as transcript
        // noise to a model with no role concept.
        const result = flattenIrToPrompt(
            makeIr([{ role: 'user', parts: [{ type: 'text', text: 'What happens?' }] }]),
        );
        expect(result.prompt).toBe('What happens?');
    });

    it('labels roles when the prompt actually has more than one', () => {
        const result = flattenIrToPrompt(
            makeIr([
                { role: 'system', parts: [{ type: 'text', text: 'Be terse.' }] },
                { role: 'user', parts: [{ type: 'text', text: 'What happens?' }] },
            ]),
        );
        expect(result.prompt).toBe('System: Be terse.\n\nUser: What happens?');
    });

    it('carries entity anchor names through so Pegasus can bind them', () => {
        const result = flattenIrToPrompt(
            makeIr([{ role: 'user', parts: [{ type: 'text', text: 'Find <@Ada>.' }] }], {
                entityAnchors: [{ name: 'Ada', mediaType: 'image', mediaUrl: IMG }],
            }),
        );

        expect(result.media).toEqual([{ url: IMG, mediaClass: 'image', entityName: 'Ada' }]);
        expect(result.prompt).toContain('<@Ada>');
    });

    it('carries an inline entity_ref part as named media', () => {
        const result = flattenIrToPrompt(
            makeIr([
                {
                    role: 'user',
                    parts: [
                        { type: 'entity_ref', entityName: 'Ada', mediaUrl: IMG, mediaType: 'image', text: 'in red' },
                    ],
                },
            ]),
        );

        expect(result.media[0]).toEqual({ url: IMG, mediaClass: 'image', entityName: 'Ada' });
        expect(result.prompt).toBe('in red');
    });

    it('includes a schema part in the flattened body', () => {
        const result = flattenIrToPrompt(
            makeIr([
                { role: 'user', parts: [{ type: 'json_schema', jsonSchema: { type: 'object' } }] },
            ]),
        );
        expect(result.prompt).toContain('"type": "object"');
    });

    it('returns an empty prompt and no media for an empty IR', () => {
        // Unlike the CoreMessage path this does not throw: the Pegasus adapter
        // rejects an empty request with its own mode check, which names the real
        // problem.
        expect(flattenIrToPrompt(makeIr([]))).toEqual({ prompt: '', media: [] });
    });
});
