/**
 * ElevenLabs text-to-speech voice selection.
 *
 * `input.voiceId` is a first-class, validated field on AudioGenerateRequestSchema.
 * It becomes a URL path segment at ElevenLabs, so the schema refuses anything that
 * is not identifier-shaped. A voice in `options.voiceId` / `options.voice_id` is
 * refused with a 422 rather than honoured.
 */
import { describe, it, expect } from 'vitest';
import { AudioGenerateRequestSchema } from '../../api/models.js';
import { splitElevenLabsVoice } from '../../workers/async-job-worker/media-generator.js';
import { ElevenLabsError } from '../../infra/elevenlabs-adapter.js';

const parse = (input: Record<string, unknown>) =>
    AudioGenerateRequestSchema.safeParse({ model: 'elevenlabs/eleven_v3', input: { prompt: 'hi', ...input } });

describe('AudioGenerateRequestSchema input.voiceId', () => {
    it('keeps a valid voice id through parsing', () => {
        const r = parse({ voiceId: 'JBFqnCBsd6RMkjVDRZzb' });
        expect(r.success && r.data.input.voiceId).toBe('JBFqnCBsd6RMkjVDRZzb');
    });

    it('stays optional (sound effects and music take no voice)', () => {
        const r = parse({});
        expect(r.success).toBe(true);
    });

    it.each(['../admin', 'a/b', 'has space', '', 'x'.repeat(65)])('refuses %j', (voiceId) => {
        expect(parse({ voiceId }).success).toBe(false);
    });
});

describe('splitElevenLabsVoice', () => {
    it('uses the schema field after the request schema has parsed it', () => {
        const r = parse({ voiceId: 'abc', options: { voice_settings: { stability: 0.4 } } });
        expect(r.success).toBe(true);
        expect(splitElevenLabsVoice(r.success ? r.data.input : {})).toEqual({
            voiceId: 'abc',
            extra: { voice_settings: { stability: 0.4 } },
        });
    });

    it.each([{ voiceId: 'a' }, { voice_id: 'b' }, { voiceId: 'a', voice_id: 'b', seed: 1 }])(
        'refuses a voice in options %j with a 422',
        (options) => {
            let error: unknown;
            try {
                splitElevenLabsVoice({ voiceId: 'top', options });
            } catch (e) {
                error = e;
            }
            expect(error).toBeInstanceOf(ElevenLabsError);
            expect((error as { statusCode?: number }).statusCode).toBe(422);
            expect((error as Error).message).toMatch(/input\.voiceId/);
        },
    );

    it('passes the remaining options through as the body', () => {
        expect(splitElevenLabsVoice({ voiceId: 'top', options: { seed: 1 } })).toEqual({
            voiceId: 'top',
            extra: { seed: 1 },
        });
    });

    it('sends no voice for an empty input.voiceId, falling back to the adapter default', () => {
        expect(splitElevenLabsVoice({ voiceId: '  ' })).toEqual({});
        expect(splitElevenLabsVoice({})).toEqual({});
    });
});
