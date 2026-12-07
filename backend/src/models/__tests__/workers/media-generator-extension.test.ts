/**
 * Extension derivation for stored media artifacts.
 *
 * Pinned because the modality alone is the wrong source of truth: ACE-Step
 * answers `audio/wav` and a hardcoded `.mp3` produced a WAVE file named `.mp3`
 * (observed live). Asset classification reads both the extension and the
 * Content-Type when such a result is ingested, so the two disagreeing is how a
 * valid clip becomes the wrong kind of media.
 */
import { describe, it, expect } from 'vitest';
import { extensionFor } from '../../workers/async-job-worker/media-generator.js';

describe('extensionFor', () => {
    it('follows the provider Content-Type, not the modality', () => {
        expect(extensionFor('audio', 'audio/wav')).toBe('wav');
        expect(extensionFor('audio', 'audio/mpeg')).toBe('mp3');
        expect(extensionFor('audio', 'audio/ogg')).toBe('ogg');
        expect(extensionFor('video', 'video/mp4')).toBe('mp4');
        expect(extensionFor('video', 'video/quicktime')).toBe('mov');
        expect(extensionFor('image', 'image/jpeg')).toBe('jpg');
    });

    it('tolerates parameters and casing on the header', () => {
        expect(extensionFor('audio', 'AUDIO/WAV; codecs=1')).toBe('wav');
    });

    it('falls back per modality when the provider says nothing', () => {
        expect(extensionFor('audio', null)).toBe('wav');
        expect(extensionFor('video', null)).toBe('mp4');
        expect(extensionFor('image', null)).toBe('png');
        expect(extensionFor('audio', 'application/octet-stream')).toBe('wav');
    });
});
