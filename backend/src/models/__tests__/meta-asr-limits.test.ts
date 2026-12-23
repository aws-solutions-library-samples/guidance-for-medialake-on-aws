/**
 * Meta caps `POST /v1/asr/transcribe` at 32 MB per request and 10 minutes of audio.
 * The adapter buffers up to 150 MB, so a longer recording must be split into clips
 * Meta accepts and stitched back together — not sent whole and refused.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ResolvedModel } from '../domain/models.js';

const {
    transcribeWithMeta,
    parseWav,
    splitWavForMeta,
    mergeMetaClipPayloads,
    wavDurationSeconds,
    META_ASR_MAX_CLIP_SECONDS,
    TranscriptionError,
    _setFetchFn,
    _resetFetchFn,
} = await import('../infra/transcription-adapters.js');

/** Mono 16-bit PCM WAV of `seconds` at `rate` Hz (silence). */
function wav(seconds: number, rate = 16_000): Uint8Array {
    const dataSize = Math.round(seconds * rate) * 2;
    const out = new Uint8Array(44 + dataSize);
    const v = new DataView(out.buffer);
    const put = (at: number, t: string) =>
        [...t].forEach((c, i) => (out[at + i] = c.charCodeAt(0)));
    put(0, 'RIFF');
    v.setUint32(4, 36 + dataSize, true);
    put(8, 'WAVE');
    put(12, 'fmt ');
    v.setUint32(16, 16, true);
    v.setUint16(20, 1, true); // PCM
    v.setUint16(22, 1, true); // mono
    v.setUint32(24, rate, true);
    v.setUint32(28, rate * 2, true);
    v.setUint16(32, 2, true);
    v.setUint16(34, 16, true);
    put(36, 'data');
    v.setUint32(40, dataSize, true);
    return out;
}

const model = { providerModelId: 'muse-voice-transcribe-1.0' } as ResolvedModel;

afterEach(() => _resetFetchFn());

describe('WAV parsing and splitting', () => {
    it('reads the PCM layout and duration', () => {
        const layout = parseWav(wav(3))!;
        expect(layout.sampleRate).toBe(16_000);
        expect(layout.blockAlign).toBe(2);
        expect(wavDurationSeconds(layout)).toBeCloseTo(3);
    });

    it('leaves a short file as one clip', () => {
        expect(splitWavForMeta(wav(5)).clips).toHaveLength(1);
    });

    it('cuts a 25-minute file into clips under 10 minutes, each a valid WAV', () => {
        const { clips } = splitWavForMeta(wav(25 * 60));
        expect(clips.length).toBe(3);
        for (const clip of clips) {
            const layout = parseWav(clip.audio)!;
            expect(layout).not.toBeNull();
            expect(wavDurationSeconds(layout)).toBeLessThanOrEqual(META_ASR_MAX_CLIP_SECONDS);
            expect(clip.audio.byteLength).toBeLessThan(32_000_000);
        }
        expect(clips.map((c) => c.offsetMs)).toEqual([0, 590_000, 1_180_000]);
    });

    it('splits by size too (24 kHz stays under 32 MB per clip)', () => {
        const { clips } = splitWavForMeta(wav(9 * 60, 48_000));
        for (const clip of clips) expect(clip.audio.byteLength).toBeLessThan(32_000_000);
        expect(clips.length).toBeGreaterThan(1);
    });

    it('shifts turn times and keeps speaker labels per clip', () => {
        const merged = mergeMetaClipPayloads([
            {
                offsetMs: 0,
                payload: {
                    transcript: 'one',
                    audioDurationMs: 1000,
                    turns: [{ startMs: 0, endMs: 900, transcript: 'one', speaker: 'A' }],
                },
            },
            {
                offsetMs: 590_000,
                payload: {
                    transcript: 'two',
                    audioDurationMs: 2000,
                    turns: [{ startMs: 100, endMs: 800, transcript: 'two', speaker: 'A' }],
                },
            },
        ]);
        expect(merged.transcript).toBe('one two');
        expect(merged.audioDurationMs).toBe(3000);
        const turns = merged.turns as { startMs: number; speaker: string }[];
        expect(turns[1].startMs).toBe(590_100);
        // "A" in clip 2 is not known to be "A" in clip 1.
        expect(turns.map((t) => t.speaker)).toEqual(['A@part1', 'A@part2']);
    });
});

describe('transcribeWithMeta with a long recording', () => {
    it('sends one request per clip and returns one stitched transcript', async () => {
        const audio = wav(12 * 60);
        const asr = vi.fn(async (_url: unknown, init?: RequestInit) => {
            const form = init!.body as FormData;
            const clip = new Uint8Array(await (form.get('audio') as Blob).arrayBuffer());
            const seconds = wavDurationSeconds(parseWav(clip)!);
            return new Response(
                JSON.stringify({
                    transcript: `clip of ${Math.round(seconds)}s`,
                    audioDurationMs: Math.round(seconds * 1000),
                    turns: [{ startMs: 0, endMs: 1000, transcript: 'hello' }],
                }),
                { status: 200 },
            );
        });
        _setFetchFn((async (url: unknown, init?: RequestInit) => {
            if (String(url).includes('/v1/asr/transcribe')) return asr(url, init);
            return new Response(audio as unknown as BodyInit, {
                status: 200,
                headers: { 'content-length': String(audio.byteLength) },
            });
        }) as typeof fetch);

        const result = await transcribeWithMeta(
            model,
            { apiKey: 'k' },
            { audioUrl: 'https://signed/a.wav' },
        );
        expect(asr).toHaveBeenCalledTimes(2);
        expect(result.durationSeconds).toBeCloseTo(720, 0);
        expect(result.segments.map((s) => s.timeRange)).toHaveLength(2);
        expect(result.text).toBe('clip of 590s clip of 130s');
    });

    it('refuses a non-WAV body over 32 MB before calling Meta', async () => {
        const big = new Uint8Array(31 * 1024 * 1024);
        const asr = vi.fn();
        _setFetchFn((async (url: unknown) => {
            if (String(url).includes('/v1/asr/transcribe')) return asr();
            return new Response(big, { status: 200 });
        }) as typeof fetch);
        await expect(
            transcribeWithMeta(model, { apiKey: 'k' }, { audioUrl: 'https://signed/a.mp3' }),
        ).rejects.toBeInstanceOf(TranscriptionError);
        expect(asr).not.toHaveBeenCalled();
    });
});
