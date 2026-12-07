/**
 * Unit tests for deriveCapabilities() — what a synced provider model can be
 * picked for.
 *
 * Capabilities are DERIVED from modality pairs rather than stored, so this
 * function alone decides what every capability-filtered picker offers. Two
 * behaviours it has to get right, both observed on a live deployment's
 * catalog (1,517 synced models):
 *
 *  1. `chat` needs text on BOTH sides. Keying it off the output alone made all
 *     14 speech-in/text-out models advertise themselves as chat models, so the
 *     chat picker offered a voice-activity detector and four Whisper variants —
 *     none of which can accept a prompt.
 *  2. "Sound" has two spellings in the wild. fal reports `audio`; Bedrock's
 *     Nova Sonic and Mistral Voxtral families report `speech`. Matching only
 *     `audio` hid every Bedrock speech model from both the `audio` and
 *     `transcribe` pickers — 5 models, all first-party and in-account.
 */
import { describe, it, expect } from 'vitest';
import type { ProviderModel } from '../../domain/models.js';
import { deriveCapabilities } from '../../domain/catalog-resolver.js';

/** Minimal ProviderModel carrying only the fields the derivation reads. */
function model(
    inputModalities: string[],
    outputModalities: string[],
    inferenceTypesSupported: string[] = ['ON_DEMAND'],
): ProviderModel {
    return {
        providerId: 'fal',
        tenantId: 'default',
        providerModelId: 'test/model',
        modelName: 'Test Model',
        providerName: 'test',
        region: 'us-east-1',
        inputModalities,
        outputModalities,
        responseStreamingSupported: false,
        inferenceTypesSupported,
        status: 'active',
        lastSyncedAt: '2026-07-27T00:00:00.000Z',
    } as unknown as ProviderModel;
}

describe('deriveCapabilities', () => {
    it('honors an alias’s declared capability verbatim and derives nothing else', () => {
        expect(deriveCapabilities(model(['audio'], ['text']), 'embed')).toEqual(['embed']);
    });

    describe('chat requires text on both sides', () => {
        it('claims chat for a text-in/text-out LLM', () => {
            expect(deriveCapabilities(model(['text'], ['text']))).toContain('chat');
        });

        it('claims chat for a multimodal model that still accepts text', () => {
            // Vision models (text+image in, text out) are legitimately chat.
            expect(deriveCapabilities(model(['text', 'image'], ['text']))).toContain('chat');
        });

        it('does NOT claim chat for a speech-to-text model', () => {
            // fal-ai/wizper — audio in, text out. Cannot accept a prompt.
            expect(deriveCapabilities(model(['audio'], ['text']))).not.toContain('chat');
        });

        it('does NOT claim chat for an image generator', () => {
            expect(deriveCapabilities(model(['text'], ['image']))).not.toContain('chat');
        });

        it('falls back to chat when the catalog declares no modalities at all', () => {
            // An under-described entry must stay selectable somewhere rather
            // than vanishing from every picker.
            expect(deriveCapabilities(model([], []))).toEqual(['chat']);
        });
    });

    describe('transcribe is derived from the audio-in/text-out pair', () => {
        it('claims transcribe for fal’s `audio` spelling', () => {
            expect(deriveCapabilities(model(['audio'], ['text']))).toContain('transcribe');
        });

        it('claims transcribe for Bedrock’s `speech` spelling', () => {
            // bedrock/mistral.voxtral-small-24b-2507 — speech+text in, text out.
            expect(deriveCapabilities(model(['speech', 'text'], ['text']))).toContain('transcribe');
        });

        it('claims transcribe for a speech-in model that also emits speech', () => {
            // bedrock/amazon.nova-sonic-v1:0 — speech in, speech+text out.
            const caps = deriveCapabilities(model(['speech'], ['speech', 'text']));
            expect(caps).toContain('transcribe');
            expect(caps).toContain('audio');
            expect(caps).not.toContain('chat');
        });

        it('claims transcribe for a broad multimodal model that accepts speech', () => {
            // bedrock/amazon.nova-2-pro — text+image+speech+video in, text out.
            const caps = deriveCapabilities(model(['text', 'image', 'speech', 'video'], ['text']));
            expect(caps).toContain('transcribe');
            // It accepts text, so it remains a chat model too.
            expect(caps).toContain('chat');
        });

        it('does NOT claim transcribe for text-to-speech (the inverse direction)', () => {
            expect(deriveCapabilities(model(['text'], ['audio']))).not.toContain('transcribe');
            expect(deriveCapabilities(model(['text'], ['speech']))).not.toContain('transcribe');
        });

        it('does NOT claim transcribe when audio goes in but text does not come out', () => {
            expect(deriveCapabilities(model(['audio'], ['audio']))).not.toContain('transcribe');
        });
    });

    describe('output-modality capabilities', () => {
        it('claims audio for either sound spelling on the output side', () => {
            expect(deriveCapabilities(model(['text'], ['audio']))).toContain('audio');
            expect(deriveCapabilities(model(['text'], ['speech']))).toContain('audio');
        });

        it('claims image and video from the output modality', () => {
            expect(deriveCapabilities(model(['text'], ['image']))).toContain('image');
            expect(deriveCapabilities(model(['text'], ['video']))).toContain('video');
        });

        it('claims embed from either the output modality or the inference type', () => {
            expect(deriveCapabilities(model(['text'], ['EMBEDDING'.toLowerCase()]))).toContain('embed');
            expect(deriveCapabilities(model(['text'], ['text'], ['EMBEDDING']))).toContain('embed');
        });

        it('is case-insensitive about modality tokens', () => {
            expect(deriveCapabilities(model(['AUDIO'], ['TEXT']))).toContain('transcribe');
            expect(deriveCapabilities(model(['Speech'], ['Text']))).toContain('transcribe');
        });
    });

    describe('rerank is declared, never derived', () => {
        it('is not derived from a text-in text-out model', () => {
            // The whole reason it is declared. A cross-encoder takes text and returns text,
            // so deriving it would hand the rerank capability to EVERY chat model in the
            // catalog — and a chat model answers a rerank request with prose, which scores
            // nothing and reorders nothing while the caller reports that reranking ran.
            expect(deriveCapabilities(model(['text'], ['text']))).not.toContain('rerank');
        });

        it('is not derived from any modality pair', () => {
            const pairs: Array<[string[], string[]]> = [
                [['text'], ['text']],
                [['text'], ['embedding']],
                [['audio'], ['text']],
                [['text'], ['image']],
                [['image', 'text'], ['text']],
            ];
            for (const [inp, out] of pairs) {
                expect(deriveCapabilities(model(inp, out))).not.toContain('rerank');
            }
        });

        it('is honoured when an alias declares it', () => {
            // Declared short-circuits the derivation entirely, which is what makes the
            // alias an operator wrote the only source of this capability.
            expect(deriveCapabilities(model(['text'], ['text']), 'rerank')).toEqual(['rerank']);
        });

        it('a declared rerank model does not also advertise chat', () => {
            // Otherwise the chat picker would offer a cross-encoder, which cannot hold a
            // conversation — the mirror of the bug that made every Whisper variant a chat
            // model.
            expect(deriveCapabilities(model(['text'], ['text']), 'rerank')).not.toContain('chat');
        });
    });

    describe('a declared audio-analysis model reads audio, it does not generate it', () => {
        /** The same modalities, now declaring the audio-analysis contract. */
        const analysis = (inp: string[], out: string[]): ProviderModel => ({
            ...model(inp, out),
            providerId: 'audioshake',
            audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-separate' },
        });

        it('derives no generative audio capability from audio-file output', () => {
            // AudioShake stem models return WAVs. Without the rule they would sit in the
            // `audio` picker beside ElevenLabs text-to-speech.
            expect(deriveCapabilities(model(['audio', 'video'], ['audio']))).toContain('audio');
            expect(deriveCapabilities(analysis(['audio', 'video'], ['audio']))).not.toContain('audio');
        });

        it('does not fall back to chat once audio is withheld', () => {
            // The fallback is for UNDER-described rows; this one declares its contract.
            expect(deriveCapabilities(analysis(['audio', 'video'], ['audio']))).toEqual([]);
            expect(deriveCapabilities(analysis(['audio'], ['metadata']))).toEqual([]);
        });

        it('keeps transcribe, and gives a transcript-in, text-out model no chat', () => {
            // Lyric transcription is speech-to-text; alignment takes a transcript as
            // text but cannot follow a prompt.
            expect(deriveCapabilities(analysis(['audio', 'video'], ['text']))).toEqual(['transcribe']);
            expect(deriveCapabilities(analysis(['audio', 'video', 'text'], ['text']))).toEqual([
                'transcribe',
            ]);
        });

        it('leaves an alias-declared capability alone', () => {
            expect(deriveCapabilities(analysis(['audio'], ['audio']), 'audio')).toEqual(['audio']);
        });
    });
});
