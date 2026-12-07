/**
 * AudioShake's analysis results, normalised into the blocks Media Lake's nodes read.
 *
 * Why this is a module of its own: it is the contract. AudioShake answers each
 * analysis model with a JSON document of its own shape — speaker turns under
 * `results.diarization`, music windows as a bare array, identification events under
 * `events` — and the collect nodes read ONE provider-neutral block per mode.
 * Everything here is pure. `audioshake-task.ts` submits the task, copies the
 * document into S3 and reads it back; this turns it into the block and nothing else,
 * so the contract can be pinned without a fake API or a fake bucket.
 *
 * ## Parsing posture
 *
 * The documents are AudioShake's, and AudioShake has changed what it returns without
 * notice before (its live catalog disagrees with its own docs), so
 * no field is trusted for its type:
 *
 * - An entry whose times are not finite numbers, or that ends where or before it
 *   starts, is dropped and counted. One bad entry costs that entry, not the job — but a
 *   list whose EVERY entry is unreadable is refused (`AUDIOSHAKE_RESULT_UNREADABLE`):
 *   that is a changed shape, and reading it as "nothing found" is how a renamed field
 *   turned an asset full of music into "no music" (verified live 2026-10-15).
 * - A time before zero is clamped to zero. It can only be rounding at the start of
 *   the audio, and the region contract downstream refuses a negative offset.
 * - A document in no documented shape is refused with `AUDIOSHAKE_RESULT_UNREADABLE`,
 *   naming its top-level type or keys and never a value: a provider value has no
 *   place in a stored error.
 *
 */

import { AudioShakeApiError } from '../../infra/audioshake-client.js';

/** The Media Lake modes an AudioShake analysis model is reached through. */
export type AudioShakeAnalysisMode =
    | 'audio-diarize'
    | 'audio-detect-music'
    | 'audio-identify-music'
    | 'audio-transcribe'
    | 'audio-align';

/**
 * Longest lyric transcript kept, in characters: the Models Service's own cap on a
 * transcript it accepts (`input.transcript`). A lyric transcript of AudioShake's
 * longest input (2,700 s) is a few tens of kilobytes, so the bound only stops a
 * malformed document from inflating the result.
 */
export const MAX_TRANSCRIPT_CHARS = 1_000_000;

/** Longest lyric line or word kept, in characters, for the same reason. */
const MAX_LYRIC_TEXT_CHARS = 2_000;

/**
 * The width of AudioShake's music-detection windows, in seconds. The detector scores
 * fixed 10-second intervals, so a segment edge is only as precise
 * as this; it is published with the result so a consumer does not read more
 * precision into an edge than the detector has.
 */
export const MUSIC_DETECTION_INTERVAL_SECONDS = 10;

/**
 * Most music regions one result carries: the Models Service's cap on
 * `input.regions` (`InvokeRequestSchema`). The regions exist to be handed to the
 * next request — separation, lyric transcription — as its music regions, and a list
 * over the cap would be refused there, after detection had already been paid for.
 */
export const MAX_MUSIC_REGIONS = 200;

/**
 * Regions this close are one region, in milliseconds. Adjacent 10-second windows meet
 * exactly, but each edge is rounded from seconds on its own, so "touching" allows a
 * millisecond of slack; without it two windows that meet could stay apart.
 */
export const MUSIC_REGION_JOIN_GAP_MS = 1;

/**
 * Longest cue-sheet text kept, in characters. A title, artist, album or label is a
 * name, not prose; the bound keeps one malformed entry from inflating every lane
 * segment it is written into.
 */
const MAX_TEXT_CHARS = 512;

/** Most artists kept per identified track, for the same reason. */
const MAX_ARTISTS = 32;

/** Most top-level keys an unreadable document's description names. */
const MAX_DESCRIBED_KEYS = 12;

// ─── Result blocks (the contract the collect nodes read) ──────────────

export interface SpeakerSegment {
    /** `SPEAKER_NN`, the form `multi_voice` speaker tracks carry, so the two can be joined. */
    speaker: string;
    /** Seconds from the start of the audio. */
    start: number;
    end: number;
}

export interface DiarizationResult {
    segments: SpeakerSegment[];
    /** AudioShake's count, else the distinct speakers in `segments`, else null. */
    numSpeakers: number | null;
    confidence: { assignment: number | null };
}

export interface MusicSegment {
    start: number;
    end: number;
    /** AudioShake's score for the window; null when it gave none. */
    confidence: number | null;
}

export interface MusicRegion {
    startMs: number;
    endMs: number;
}

export interface MusicDetectionResult {
    intervalSeconds: number;
    segments: MusicSegment[];
    hasMusic: boolean;
    /** `segments` merged and capped at {@link MAX_MUSIC_REGIONS}, in milliseconds. */
    regions: MusicRegion[];
}

export interface MusicEvent {
    start: number;
    end: number;
    musicDetected: boolean;
    musicIdentified: boolean;
    detectionConfidence: number | null;
    // Present only on an identified event, and only when AudioShake gave a value.
    identificationConfidence?: number;
    title?: string;
    artists?: string[];
    album?: string;
    label?: string;
    releaseDate?: string;
    isrc?: string;
}

export interface MusicIdentificationResult {
    events: MusicEvent[];
}

export interface LyricTranscriptionResult {
    /** The lyrics as AudioShake wrote them, one line per line; empty when nothing was sung. */
    text: string;
    /** The language AudioShake reports (an ISO 639 code), or null. */
    language: string | null;
}

export interface LyricWord {
    start: number;
    end: number;
    text: string;
}

export interface LyricLine {
    /** Seconds from the start of the audio. */
    start: number;
    end: number;
    text: string;
    /** The line's words in time order; empty when AudioShake timed the line only. */
    words: LyricWord[];
}

export interface LyricAlignmentResult {
    /** The whole transcript AudioShake aligned: the one sent, or its own. */
    text: string;
    language: string | null;
    lines: LyricLine[];
}

/** One mode's block, the key it is stored under, and the job's inline summary. */
export type NormalisedAnalysis = { dropped: number } & (
    | {
          key: 'diarization';
          block: DiarizationResult;
          summary: { segmentCount: number; numSpeakers?: number };
      }
    | {
          key: 'musicDetection';
          block: MusicDetectionResult;
          summary: { segmentCount: number; hasMusic: boolean };
      }
    | {
          key: 'musicIdentification';
          block: MusicIdentificationResult;
          summary: { eventCount: number; identifiedCount: number };
      }
    | {
          key: 'transcription';
          block: LyricTranscriptionResult;
          summary: { characterCount: number; lineCount: number; language?: string };
      }
    | {
          key: 'alignment';
          block: LyricAlignmentResult;
          summary: { lineCount: number; wordCount: number; language?: string };
      }
);

// ─── Entry point ──────────────────────────────────────────────────────

/** The mode in words, for messages: `diarization`, `music detection`, `lyric alignment`, … */
export function describeAnalysisMode(mode: AudioShakeAnalysisMode): string {
    switch (mode) {
        case 'audio-diarize':
            return 'diarization';
        case 'audio-detect-music':
            return 'music detection';
        case 'audio-identify-music':
            return 'music identification';
        case 'audio-transcribe':
            return 'lyric transcription';
        case 'audio-align':
            return 'lyric alignment';
    }
}

/**
 * Normalise AudioShake's result document for one analysis mode.
 *
 * @returns the mode's block, the key it is stored under in the result document, a
 *   summary small enough for the job record, and how many entries were dropped
 * @throws {AudioShakeApiError} `AUDIOSHAKE_RESULT_UNREADABLE` when the document is in
 *   none of the mode's documented shapes
 */
export function normaliseAudioShakeAnalysis(
    mode: AudioShakeAnalysisMode,
    document: unknown,
): NormalisedAnalysis {
    switch (mode) {
        case 'audio-diarize':
            return normaliseDiarization(document);
        case 'audio-detect-music':
            return normaliseMusicDetection(document);
        case 'audio-identify-music':
            return normaliseMusicIdentification(document);
        case 'audio-transcribe':
            return normaliseTranscription(document);
        case 'audio-align':
            return normaliseAlignment(document);
    }
}

// ─── Diarization ──────────────────────────────────────────────────────

/**
 * `{ results: { diarization: { segments: [{ speaker, start, end }], num_speakers,
 * scores: { scores: { assignment_confidence } } } } }`, or the same `diarization`
 * object at the top level — the two places the separation path's `multi_voice`
 * results have also been read from.
 */
function normaliseDiarization(document: unknown): NormalisedAnalysis {
    const root = asRecord(document);
    const candidate = asRecord(root.results).diarization ?? root.diarization;
    if (!isRecord(candidate) || !Array.isArray(candidate.segments)) {
        throw unreadable(
            'diarization',
            '{ results: { diarization: { segments: [...] } } }',
            document,
        );
    }

    let dropped = 0;
    const segments: SpeakerSegment[] = [];
    for (const raw of candidate.segments) {
        const entry = asRecord(raw);
        const speaker = speakerLabel(entry.speaker);
        const span = timeSpan(entry.start, entry.end);
        if (speaker === null || !span) {
            dropped += 1;
            continue;
        }
        segments.push({ speaker, ...span });
    }
    refuseIfNothingReadable('diarization', candidate.segments, segments.length);
    segments.sort(byTime);

    const reported = countOf(candidate.num_speakers ?? candidate.numSpeakers);
    const numSpeakers =
        reported ?? (segments.length > 0 ? new Set(segments.map((s) => s.speaker)).size : null);
    const outer = asRecord(candidate.scores);
    const scores = asRecord(outer.scores ?? outer);
    return {
        key: 'diarization',
        block: {
            segments,
            numSpeakers,
            confidence: { assignment: finiteNumber(scores.assignment_confidence) },
        },
        summary: {
            segmentCount: segments.length,
            ...(numSpeakers !== null ? { numSpeakers } : {}),
        },
        dropped,
    };
}

// ─── Music detection ──────────────────────────────────────────────────

/**
 * A JSON array of `{ start, end, confidence }`, one per range AudioShake found music in;
 * also accepted wrapped as `{ segments: [...] }` or `{ results: [...] }`.
 *
 * Two spellings of the times are read, `start`/`end` first. AudioShake documents
 * `start_time`/`end_time`, but its live output (verified 2026-10-15) spells them
 * `start`/`end` — and it merges adjacent windows into one range (10–50 s), so a range
 * can be longer than the 10-second detection window. Reading only the documented
 * spelling dropped every live entry and reported "no music" for an asset that had it.
 *
 * Every returned range counts as music, whatever its score: AudioShake documents the
 * output as the time ranges where music is present, so the score says how sure it is,
 * not whether it is.
 */
function normaliseMusicDetection(document: unknown): NormalisedAnalysis {
    const root = asRecord(document);
    const entries = Array.isArray(document)
        ? document
        : [root.segments, root.results].find(Array.isArray);
    if (!entries) {
        throw unreadable('music detection', 'an array of { start, end, confidence }', document);
    }

    let dropped = 0;
    const segments: MusicSegment[] = [];
    for (const raw of entries as unknown[]) {
        const entry = asRecord(raw);
        const span = timeSpan(entry.start ?? entry.start_time, entry.end ?? entry.end_time);
        if (!span) {
            dropped += 1;
            continue;
        }
        segments.push({ ...span, confidence: finiteNumber(entry.confidence) });
    }
    refuseIfNothingReadable('music detection', entries as unknown[], segments.length);
    segments.sort(byTime);

    const hasMusic = segments.length > 0;
    return {
        key: 'musicDetection',
        block: {
            intervalSeconds: MUSIC_DETECTION_INTERVAL_SECONDS,
            segments,
            hasMusic,
            regions: mergeMusicRegions(segments),
        },
        summary: { segmentCount: segments.length, hasMusic },
        dropped,
    };
}

/**
 * Music segments as region hints: in milliseconds, merged where they overlap or touch,
 * sorted, and at most `cap` of them.
 *
 * Over the cap, the regions separated by the SMALLEST gap are merged first, until
 * `cap` remain. That spends the cap where it costs least: what a merge adds to a
 * region is the gap it closes, so the extra audio a downstream separation is billed
 * for — and the non-music it is handed — is as little as the cap allows, and the
 * longest stretches without music stay boundaries.
 *
 * Implemented as "close the n − cap smallest gaps" rather than by re-scanning after
 * every merge. The two are the same: once overlapping and touching regions are
 * merged, the regions are disjoint and in order, so merging two neighbours leaves
 * every other gap exactly as it was. Ties close the earliest gap first, as a scan
 * from the start would. Sorting the gaps once keeps a pathological document (tens of
 * thousands of windows) at O(n log n) instead of O(n²).
 */
export function mergeMusicRegions(
    spans: ReadonlyArray<{ start: number; end: number }>,
    cap: number = MAX_MUSIC_REGIONS,
): MusicRegion[] {
    const limit = Math.max(1, Math.floor(cap));
    const ordered = spans
        .map((span) => ({ startMs: Math.round(span.start * 1000), endMs: Math.round(span.end * 1000) }))
        // A window shorter than half a millisecond rounds to nothing; it holds no region.
        .filter((region) => region.endMs > region.startMs)
        .sort((a, b) => a.startMs - b.startMs || a.endMs - b.endMs);

    const merged: MusicRegion[] = [];
    for (const region of ordered) {
        const last = merged[merged.length - 1];
        if (last && region.startMs - last.endMs <= MUSIC_REGION_JOIN_GAP_MS) {
            last.endMs = Math.max(last.endMs, region.endMs);
        } else {
            merged.push({ ...region });
        }
    }
    if (merged.length <= limit) return merged;

    // Gap i lies between merged[i] and merged[i + 1].
    const closing = new Set(
        merged
            .slice(1)
            .map((region, index) => ({ index, size: region.startMs - merged[index].endMs }))
            .sort((a, b) => a.size - b.size || a.index - b.index)
            .slice(0, merged.length - limit)
            .map((gap) => gap.index),
    );
    const capped: MusicRegion[] = [];
    merged.forEach((region, index) => {
        const last = capped[capped.length - 1];
        if (last && closing.has(index - 1)) last.endMs = Math.max(last.endMs, region.endMs);
        else capped.push({ ...region });
    });
    return capped;
}

// ─── Music identification ─────────────────────────────────────────────

/**
 * `{ events: [{ start_time_s, end_time_s, music_detected, music_identified,
 * detection_confidence, identification_confidence?, title?, artists?, album?, label?,
 * release_date?, isrc? }] }`, renamed to camelCase.
 *
 * The track fields are kept only on an event AudioShake says it identified. On any
 * other event they could only be a guess the provider itself did not stand behind,
 * and a cue sheet built from them would name music nobody matched.
 */
function normaliseMusicIdentification(document: unknown): NormalisedAnalysis {
    const root = asRecord(document);
    if (!Array.isArray(root.events)) {
        throw unreadable('music identification', '{ events: [...] }', document);
    }

    let dropped = 0;
    const events: MusicEvent[] = [];
    for (const raw of root.events) {
        const entry = asRecord(raw);
        const span = timeSpan(entry.start_time_s, entry.end_time_s);
        if (!span) {
            dropped += 1;
            continue;
        }
        const musicIdentified = entry.music_identified === true;
        events.push({
            ...span,
            musicDetected: entry.music_detected === true,
            musicIdentified,
            detectionConfidence: finiteNumber(entry.detection_confidence),
            ...(musicIdentified ? identificationOf(entry) : {}),
        });
    }
    refuseIfNothingReadable('music identification', root.events, events.length);
    events.sort(byTime);

    return {
        key: 'musicIdentification',
        block: { events },
        summary: {
            eventCount: events.length,
            identifiedCount: events.filter((event) => event.musicIdentified).length,
        },
        dropped,
    };
}

/** An identified event's track fields, each present only when AudioShake gave a usable value. */
function identificationOf(entry: Record<string, unknown>): Partial<MusicEvent> {
    const identificationConfidence = finiteNumber(entry.identification_confidence);
    const title = boundedText(entry.title);
    const artists = artistsOf(entry.artists);
    const album = boundedText(entry.album);
    const label = boundedText(entry.label);
    const releaseDate = boundedText(entry.release_date);
    const isrc = boundedText(entry.isrc);
    // Spread in the contract's key order, so the stored document reads in it too.
    return {
        ...(identificationConfidence !== null ? { identificationConfidence } : {}),
        ...(title ? { title } : {}),
        ...(artists.length > 0 ? { artists } : {}),
        ...(album ? { album } : {}),
        ...(label ? { label } : {}),
        ...(releaseDate ? { releaseDate } : {}),
        ...(isrc ? { isrc } : {}),
    };
}

/** Artist names as an array of strings; a lone string is one artist. */
function artistsOf(value: unknown): string[] {
    const names = Array.isArray(value) ? value : [value];
    return names.flatMap((name) => {
        const text = boundedText(name);
        return text ? [text] : [];
    }).slice(0, MAX_ARTISTS);
}

// ─── Lyric transcription ──────────────────────────────────────────────

/**
 * `{ text, metadata: { language } }`, the shape AudioShake's `transcription` model
 * answered with live (2026-10-15; its docs give none): the lyrics as plain text, one
 * line per line, and no timing at all. The language is also read from a top-level
 * `language`, the one other place a field of that name could sit.
 *
 * Empty text is a real answer — an instrumental has no lyrics — and is kept, not
 * refused. Line endings are normalised to `\n` and trailing blanks trimmed.
 */
function normaliseTranscription(document: unknown): NormalisedAnalysis {
    const root = asRecord(document);
    if (typeof root.text !== 'string') {
        throw unreadable('lyric transcription', '{ text, metadata: { language } }', document);
    }
    const text = root.text.replace(/\r\n?/g, '\n').trimEnd().slice(0, MAX_TRANSCRIPT_CHARS);
    const language = languageOf(asRecord(root.metadata).language ?? root.language);
    const lineCount = text.split('\n').filter((line) => line.trim()).length;
    return {
        key: 'transcription',
        block: { text, language },
        summary: {
            characterCount: text.length,
            lineCount,
            ...(language ? { language } : {}),
        },
        dropped: 0,
    };
}

// ─── Lyric alignment ──────────────────────────────────────────────────

/**
 * `{ text, lines: [{ start, end, text, words: [{ start, end, text }] }], metadata: {
 * language } }`, the shape AudioShake's `alignment` model answered with live
 * (2026-10-15; undocumented). It aligns a transcript it is given, or transcribes the
 * audio first when it is given none.
 *
 * A line whose times are unreadable is dropped and counted; so is a word, and a line
 * keeps the words that are readable. A line with no text of its own takes its words'
 * text. Lines and words are put in time order. An empty `lines` list is a real answer
 * (nothing was sung); a list in which no line is readable is refused, as in every mode.
 */
function normaliseAlignment(document: unknown): NormalisedAnalysis {
    const root = asRecord(document);
    if (!Array.isArray(root.lines)) {
        throw unreadable('lyric alignment', '{ text, lines: [{ start, end, text, words }] }', document);
    }

    let dropped = 0;
    let wordCount = 0;
    const lines: LyricLine[] = [];
    for (const raw of root.lines as unknown[]) {
        const entry = asRecord(raw);
        const span = timeSpan(entry.start, entry.end);
        const words: LyricWord[] = [];
        for (const rawWord of Array.isArray(entry.words) ? (entry.words as unknown[]) : []) {
            const word = asRecord(rawWord);
            const wordSpan = timeSpan(word.start, word.end);
            const wordText = lyricText(word.text);
            if (!wordSpan || !wordText) {
                dropped += 1;
                continue;
            }
            words.push({ ...wordSpan, text: wordText });
        }
        words.sort(byTime);
        const text = lyricText(entry.text) ?? lyricText(words.map((word) => word.text).join(' '));
        if (!span || !text) {
            dropped += 1;
            continue;
        }
        lines.push({ ...span, text, words });
        wordCount += words.length;
    }
    refuseIfNothingReadable('lyric alignment', root.lines as unknown[], lines.length);
    lines.sort(byTime);

    const text =
        typeof root.text === 'string'
            ? root.text.replace(/\r\n?/g, '\n').trimEnd().slice(0, MAX_TRANSCRIPT_CHARS)
            : lines.map((line) => line.text).join('\n');
    const language = languageOf(asRecord(root.metadata).language ?? root.language);
    return {
        key: 'alignment',
        block: { text, language, lines },
        summary: {
            lineCount: lines.length,
            wordCount,
            ...(language ? { language } : {}),
        },
        dropped,
    };
}

/** A lyric line's or word's text: trimmed, bounded, and absent when blank. */
function lyricText(value: unknown): string | undefined {
    if (typeof value !== 'string') return undefined;
    const text = value.replace(/\s+/g, ' ').trim();
    return text ? text.slice(0, MAX_LYRIC_TEXT_CHARS) : undefined;
}

/**
 * A language code AudioShake reported: an ISO 639 code, optionally with a region
 * (`en`, `pt-BR`), lower-cased in its language part. Anything else is not a language
 * code, and a free-text value has no place in a stored result: null.
 */
function languageOf(value: unknown): string | null {
    if (typeof value !== 'string') return null;
    const code = value.trim();
    const match = /^([A-Za-z]{2,3})(?:[-_]([A-Za-z0-9]{2,8}))?$/.exec(code);
    if (!match) return null;
    return match[2] ? `${match[1]!.toLowerCase()}-${match[2]}` : match[1]!.toLowerCase();
}

// ─── Shared parsing (also used by the separation path) ────────────────

/**
 * A speaker in the `SPEAKER_NN` form `multi_voice` speaker tracks carry, so speaker
 * turns and speaker tracks can be joined: `speaker_1` and `SPEAKER_01` and `1` are
 * one speaker. Any other non-empty label is kept as AudioShake wrote it.
 */
export function speakerLabel(value: unknown): string | null {
    if (typeof value === 'number' && Number.isInteger(value) && value >= 0) {
        return `SPEAKER_${String(value).padStart(2, '0')}`;
    }
    if (typeof value !== 'string' || !value.trim()) return null;
    const match = /^speaker[_\s-]?(\d+)$/i.exec(value.trim());
    return match ? `SPEAKER_${match[1].padStart(2, '0')}` : value.trim();
}

export function asRecord(value: unknown): Record<string, unknown> {
    return isRecord(value) ? value : {};
}

export function finiteNumber(value: unknown): number | null {
    return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

// ─── Small helpers ────────────────────────────────────────────────────

function isRecord(value: unknown): value is Record<string, unknown> {
    return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** A start and end in seconds, or null for times that are not finite or hold no time. */
function timeSpan(start: unknown, end: unknown): { start: number; end: number } | null {
    const from = finiteNumber(start);
    const to = finiteNumber(end);
    if (from === null || to === null) return null;
    const clamped = Math.max(0, from);
    return to > clamped ? { start: clamped, end: to } : null;
}

function byTime(a: { start: number; end: number }, b: { start: number; end: number }): number {
    return a.start - b.start || a.end - b.end;
}

/** A speaker count: a non-negative whole number, else null. */
function countOf(value: unknown): number | null {
    const count = finiteNumber(value);
    return count !== null && Number.isInteger(count) && count >= 0 ? count : null;
}

/** Non-empty trimmed text, bounded, else undefined. */
function boundedText(value: unknown): string | undefined {
    if (typeof value !== 'string') return undefined;
    const text = value.trim();
    return text ? text.slice(0, MAX_TEXT_CHARS) : undefined;
}

function unreadable(what: string, expected: string, document: unknown): AudioShakeApiError {
    return new AudioShakeApiError(
        `AudioShake's ${what} result is not in its documented shape: expected ${expected}, ` +
            `got ${describeShape(document)}`,
        { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_RESULT_UNREADABLE' },
    );
}

/**
 * Refuse a result that listed entries and none of them could be read.
 *
 * One unreadable entry costs that entry; every entry unreadable is a change in the
 * provider's shape, not a quiet asset. Without this a renamed field reads as "no
 * speakers" or "no music" — the music-detection result did exactly that when its
 * times arrived as `start`/`end` rather than the documented `start_time`/`end_time`.
 * An empty list is a real answer and passes.
 */
function refuseIfNothingReadable(what: string, entries: unknown[], kept: number): void {
    if (entries.length === 0 || kept > 0) return;
    const first = asRecord(entries[0]);
    const keys = Object.keys(first)
        .slice(0, MAX_DESCRIBED_KEYS)
        .map((key) => (/^[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(key) ? key : '<other>'));
    const firstShape = keys.length > 0 ? `the first has keys: ${keys.join(', ')}` : `the first is ${describeShape(entries[0])}`;
    throw new AudioShakeApiError(
        `AudioShake's ${what} result lists ${entries.length} ${entries.length === 1 ? 'entry' : 'entries'} ` +
            `and none is readable (${firstShape}); refusing to report it as an empty result`,
        { statusCode: 502, retryable: false, code: 'AUDIOSHAKE_RESULT_UNREADABLE' },
    );
}

/**
 * A document's top-level type, or an object's keys — never a value. Keys are
 * provider text too, so only identifier-shaped ones are named (a key carrying a URL
 * or a token is shown as `<other>`), and only the first few.
 */
function describeShape(document: unknown): string {
    if (document === null) return 'null';
    if (Array.isArray(document)) {
        return `an array of ${document.length} ${document.length === 1 ? 'entry' : 'entries'}`;
    }
    if (typeof document !== 'object') return `a ${typeof document}`;
    const keys = Object.keys(document);
    if (keys.length === 0) return 'an empty object';
    const named = keys
        .slice(0, MAX_DESCRIBED_KEYS)
        .map((key) => (/^[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(key) ? key : '<other>'));
    const more = keys.length > MAX_DESCRIBED_KEYS ? `, … (${keys.length} keys)` : '';
    return `an object with keys: ${named.join(', ')}${more}`;
}
