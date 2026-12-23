/**
 * Golden provider payloads for the compiled-media translator:
 * each row of the mapping table, the caller-wins merge, and the dropped list.
 */
import { describe, expect, it } from 'vitest';
import { applyGenerationMedia, mapGenerationMedia } from '../../domain/generation-translator.js';

const hero = { purpose: 'subject', name: 'hero', mediaClass: 'image', url: 'https://x/hero.png' };
const villain = { purpose: 'subject', name: 'villain', mediaClass: 'image', url: 'https://x/villain.png' };
const last = { purpose: 'last_frame', name: 'end', mediaClass: 'image', url: 'https://x/end.png' };
const ref = { purpose: 'reference', name: 'board', mediaClass: 'image', url: 'https://x/board.png' };
const style = { purpose: 'style', name: 'look', mediaClass: 'image', url: 'https://x/look.png', strength: 0.7, resourceId: 'style-9' };
const voice = { purpose: 'voice', name: 'narrator', mediaClass: 'voice', url: null, resourceId: 'voice-42' };
const source = { purpose: 'source', name: 'photo', mediaClass: 'image', url: 'https://x/photo.png' };
const first = { purpose: 'first_frame', name: 'start', mediaClass: 'image', url: 'https://x/start.png' };

describe('mapGenerationMedia', () => {
    it('never maps what the route already placed', () => {
        const out = mapGenerationMedia('fal', 'video', [source, first]);
        expect(out).toEqual({ options: {}, input: {}, droppedMedia: [] });
    });

    it('fal Kling: end frame, numbered subject elements, reference images, library voices', () => {
        const out = mapGenerationMedia('fal', 'video', [hero, villain, last, ref, voice, style]);
        expect(out.options).toEqual({
            elements: [{ frontal_image_url: 'https://x/hero.png' }, { frontal_image_url: 'https://x/villain.png' }],
            end_image_url: 'https://x/end.png',
            image_urls: ['https://x/board.png'],
            voice_ids: ['voice-42'],
        });
        expect(out.droppedMedia).toEqual(['look (style)']);
    });

    it('Higgsfield SOUL: library subject and style by prepared id, URL subject by reference URL', () => {
        const byId = mapGenerationMedia('higgsfield', 'image', [{ ...hero, resourceId: 'char-1' }, style]);
        expect(byId.options).toEqual({ custom_reference_id: 'char-1', style_id: 'style-9', style_strength: 0.7 });
        const byUrl = mapGenerationMedia('higgsfield', 'image', [hero, last]);
        expect(byUrl.options).toEqual({ image_reference_url: 'https://x/hero.png' });
        expect(byUrl.droppedMedia).toEqual(['end (last_frame)']);
    });

    it('Nova Canvas: a style reference contributes similarityStrength; subjects are dropped and named', () => {
        const out = mapGenerationMedia('bedrock', 'image', [style, hero]);
        expect(out.options).toEqual({ similarityStrength: 0.7 });
        expect(out.droppedMedia).toEqual(['hero (subject)']);
    });

    it('ElevenLabs: a library voice becomes the request voiceId', () => {
        const out = mapGenerationMedia('elevenlabs', 'audio', [voice, ref]);
        expect(out.input).toEqual({ voiceId: 'voice-42' });
        expect(out.droppedMedia).toEqual(['board (reference)']);
    });

    it('an unknown provider drops every un-placed part', () => {
        const out = mapGenerationMedia('acme', 'image', [hero, source]);
        expect(out.options).toEqual({});
        expect(out.droppedMedia).toEqual(['hero (subject)']);
    });
});

describe('applyGenerationMedia', () => {
    it('places mapped fields under the caller options (caller wins) and fills unset inputs', () => {
        const mapped = mapGenerationMedia('elevenlabs', 'audio', [voice]);
        expect(applyGenerationMedia({ prompt: 'Hi', voiceId: 'mine' }, mapped)).toEqual({ prompt: 'Hi', voiceId: 'mine' });
        expect(applyGenerationMedia({ prompt: 'Hi' }, mapped)).toEqual({ prompt: 'Hi', voiceId: 'voice-42' });

        const fal = mapGenerationMedia('fal', 'video', [last]);
        expect(applyGenerationMedia({ options: { end_image_url: 'https://mine' } }, fal).options).toEqual({
            end_image_url: 'https://mine',
        });
        expect(applyGenerationMedia({}, fal).options).toEqual({ end_image_url: 'https://x/end.png' });
    });
});
