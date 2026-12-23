/**
 * Neutral generation settings → provider fields: the caller's own
 * value wins, and a setting the provider cannot take is dropped and named.
 */
import { describe, expect, it } from 'vitest';
import { applyGenerationSettings, mapGenerationSettings } from '../../domain/generation-settings.js';

describe('mapGenerationSettings', () => {
    it('maps the fal image row and drops text-only settings', () => {
        const mapped = mapGenerationSettings('fal', 'image', {
            negativePrompt: 'blurry',
            aspectRatio: '16:9',
            count: 2,
            seed: 7,
            guidance: 3.5,
            temperature: 0.2,
            generateAudio: true,
        });
        expect(mapped.options).toEqual({
            negative_prompt: 'blurry',
            aspect_ratio: '16:9',
            num_images: 2,
            seed: 7,
            guidance_scale: 3.5,
        });
        expect(mapped.droppedSettings).toEqual(['temperature', 'generateAudio']);
    });

    it('maps the fal video row: duration is the neutral input field, audio is generate_audio', () => {
        const mapped = mapGenerationSettings('fal', 'video', { duration: 5, generateAudio: true, count: 1 });
        expect(mapped.input).toEqual({ durationSeconds: 5 });
        expect(mapped.options).toEqual({ generate_audio: true });
        expect(mapped.droppedSettings).toEqual(['count']);
    });

    it('maps Higgsfield count to batch_size and has no negative prompt', () => {
        const mapped = mapGenerationSettings('higgsfield', 'image', { count: 4, negativePrompt: 'x', enhancePrompt: true });
        expect(mapped.options).toEqual({ batch_size: 4, enhance_prompt: true });
        expect(mapped.droppedSettings).toEqual(['negativePrompt']);
    });

    it('maps ElevenLabs voice settings and language', () => {
        const mapped = mapGenerationSettings('elevenlabs', 'audio', {
            voiceSettings: { stability: 0.5 } as never,
            language: 'fr',
            duration: 12,
            aspectRatio: '1:1',
        });
        expect(mapped.options).toEqual({ voice_settings: { stability: 0.5 }, language_code: 'fr' });
        expect(mapped.input).toEqual({ durationSeconds: 12 });
        expect(mapped.droppedSettings).toEqual(['aspectRatio']);
    });

    it('maps Nova Canvas: negativeText, numberOfImages, and a known aspect ratio to pixels', () => {
        const mapped = mapGenerationSettings('bedrock', 'image', {
            negativePrompt: 'text',
            count: 3,
            aspectRatio: '16:9',
            guidance: 8,
        });
        expect(mapped.options).toEqual({ negativeText: 'text', numberOfImages: 3, cfgScale: 8 });
        expect(mapped.size).toBe('1280x720');
        expect(mapped.droppedSettings).toEqual([]);
    });

    it('drops an aspect ratio Nova Canvas has no size for, and every setting of an unknown provider', () => {
        expect(mapGenerationSettings('bedrock', 'image', { aspectRatio: '21:9' }).droppedSettings).toEqual(['aspectRatio']);
        const unknown = mapGenerationSettings('acme', 'image', { seed: 1, count: 2 });
        expect(unknown.options).toEqual({});
        expect(unknown.droppedSettings).toEqual(['seed', 'count']);
    });

    it('ignores null and undefined settings', () => {
        const mapped = mapGenerationSettings('fal', 'image', { seed: null, negativePrompt: undefined });
        expect(mapped.options).toEqual({});
        expect(mapped.droppedSettings).toEqual([]);
    });
});

describe('applyGenerationSettings', () => {
    it('places mapped fields under the caller options, which win, and fills unset inputs', () => {
        const { requestPayload, droppedSettings } = applyGenerationSettings(
            {
                prompt: 'a fox',
                options: { seed: 99 },
                promptSettings: { seed: 1, negativePrompt: 'blurry', duration: 5, temperature: 0.1 },
            },
            'fal',
            'video',
        );
        expect(requestPayload.options).toEqual({ negative_prompt: 'blurry', seed: 99 });
        expect(requestPayload.durationSeconds).toBe(5);
        expect(requestPayload.prompt).toBe('a fox');
        expect(droppedSettings).toEqual(['temperature']);
    });

    it('keeps an explicit durationSeconds and config.size over the prompt', () => {
        const { requestPayload } = applyGenerationSettings(
            { durationSeconds: 10, config: { size: '512x512' }, promptSettings: { duration: 5, aspectRatio: '1:1' } },
            'bedrock',
            'image',
        );
        expect(requestPayload.durationSeconds).toBe(10);
        expect(requestPayload.config).toEqual({ size: '512x512' });
    });

    it('fills config.size from the aspect ratio for Nova Canvas when the caller set none', () => {
        const { requestPayload } = applyGenerationSettings(
            { promptSettings: { aspectRatio: '9:16' } },
            'bedrock',
            'image',
        );
        expect(requestPayload.config).toEqual({ size: '720x1280' });
    });

    it('is a no-op for a job without prompt settings', () => {
        const request = { prompt: 'x', options: { a: 1 } };
        const result = applyGenerationSettings(request, 'fal', 'image');
        expect(result.requestPayload).toBe(request);
        expect(result.droppedSettings).toEqual([]);
    });
});
