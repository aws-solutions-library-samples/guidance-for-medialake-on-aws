/**
 * Tests for the speech-capability gate (self-hosted speech models, phase 1).
 *
 * `assertSpeechCapability` refuses a transcription request that asks for a capability
 * the resolved model's declared `speech` descriptor says it does not have. The one
 * mismatch it guards is the silent-data-loss case: `diarize: true` against a
 * `diarization: 'none'` model returns a perfectly good transcript with every speaker
 * null, which a voice pipeline reads as "nobody spoke". It is a no-op for every model
 * that declares no `speech` descriptor, so it is safe to call on any transcription.
 */

import { describe, it, expect } from 'vitest';
import {
    ModelCapabilityUnsupportedError,
    assertSpeechCapability,
} from '../../application/errors.js';

const diarizing = {
    modelId: 'internal/moss-transcribe-diarize-0-9b',
    speech: {
        diarization: 'native' as const,
        languages: ['en'],
    },
};

const nonDiarizing = {
    modelId: 'internal/some-asr',
    speech: {
        diarization: 'none' as const,
        languages: ['en'],
    },
};

describe('assertSpeechCapability', () => {
    it('is a no-op for a model with no speech descriptor', () => {
        expect(() =>
            assertSpeechCapability({ modelId: 'fal/wizper' }, { diarize: true }),
        ).not.toThrow();
    });

    it('allows diarize against a natively diarizing model (MOSS)', () => {
        expect(() => assertSpeechCapability(diarizing, { diarize: true })).not.toThrow();
    });

    it('allows a non-diarizing request against a non-diarizing model', () => {
        expect(() => assertSpeechCapability(nonDiarizing, { diarize: false })).not.toThrow();
        expect(() => assertSpeechCapability(nonDiarizing, {})).not.toThrow();
    });

    it('refuses diarize against a diarization:none model with a typed 422', () => {
        let thrown: unknown;
        try {
            assertSpeechCapability(nonDiarizing, { diarize: true });
        } catch (error) {
            thrown = error;
        }
        expect(thrown).toBeInstanceOf(ModelCapabilityUnsupportedError);
        const err = thrown as ModelCapabilityUnsupportedError;
        expect(err.code).toBe('MODEL_CAPABILITY_UNSUPPORTED');
        expect(err.statusCode).toBe(422);
        expect(err.message).toContain('internal/some-asr');
        expect(err.message).toContain('diarization');
    });

    it('does not enforce the scored language set (a steer, not a gate)', () => {
        // `speech.languages` is the scored/supported set, not a hard constraint — the
        // model may transcribe more than it is scored for, so an unscored language is
        // not refused here.
        expect(() =>
            assertSpeechCapability(diarizing, { diarize: true, language: 'de' }),
        ).not.toThrow();
    });
});
