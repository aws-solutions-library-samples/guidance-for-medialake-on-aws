/**
 * Subtitle viewer model — the pure logic behind SubtitleViewer.
 *
 * Two cue sources feed the same shape:
 *
 * 1. The `text.subtitles` segment lane (authoritative: parsed + validated by the
 *    subtitle-parse node, speakers resolved from TTML agents / WebVTT voices).
 * 2. A CLIENT-SIDE parse of the verbatim proxy, used only when the lane is empty —
 *    an asset whose pipeline has not run, or one ingested before the lane existed.
 *    Deliberately shallow (SRT/WebVTT/SBV only, `<v>` and `NAME:` speakers): it is a
 *    fallback that keeps the viewer honest and non-blank, not a second parser.
 *
 * Everything here is synchronous and unit-testable without React.
 */

export interface SubtitleCue {
  id: string;
  startMs: number;
  endMs: number;
  text: string;
  speaker: string | null;
  /** 0-based position in the source, so a validation finding can be located. */
  index: number;
}

export interface SpeakerLegendEntry {
  speaker: string;
  cueCount: number;
}

export type CueSource = 'lane' | 'proxy';

/** Segment-lane item shape (the subset the viewer reads). */
export interface LaneItemLike {
  id: string;
  startMs: number;
  endMs: number;
  payload: Record<string, unknown>;
}

// ---------------------------------------------------------------------------
// From the lane
// ---------------------------------------------------------------------------

export function cuesFromLaneItems(items: readonly LaneItemLike[]): SubtitleCue[] {
  const cues: SubtitleCue[] = [];
  for (const item of items) {
    const label = item.payload.label;
    const text = typeof label === 'string' ? label : '';
    if (!text.trim() || !(item.endMs > item.startMs)) continue;
    const speaker = item.payload.speaker;
    cues.push({
      id: item.id,
      startMs: item.startMs,
      endMs: item.endMs,
      text,
      speaker: typeof speaker === 'string' && speaker.trim() ? speaker.trim() : null,
      index: cues.length,
    });
  }
  return sortCues(cues);
}

export function sortCues(cues: SubtitleCue[]): SubtitleCue[] {
  return [...cues]
    .sort((a, b) => a.startMs - b.startMs || a.endMs - b.endMs)
    .map((c, i) => ({ ...c, index: i }));
}

// ---------------------------------------------------------------------------
// Client-side fallback parse (SRT / WebVTT / SBV)
// ---------------------------------------------------------------------------

const TS_ARROW =
  /(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,2}:)?(\d{1,2}):(\d{2})[.,](\d{1,3})/;
const TS_SBV = /^(\d+):(\d{2}):(\d{2})\.(\d{3}),(\d+):(\d{2}):(\d{2})\.(\d{3})\s*$/;
const VOICE = /^<v(?:\.[^\s>]*)?\s+([^>]+)>/;
const TAGS = /<[^>]+>/g;
const CAPS_PREFIX = /^\s*([A-Z][A-Z0-9 .'-]{0,39}):\s+(?=\S)/;

function toMs(h: string | undefined, m: string, s: string, frac: string): number {
  const hours = h ? parseInt(h.replace(':', ''), 10) : 0;
  return (
    (hours * 3600 + parseInt(m, 10) * 60 + parseInt(s, 10)) * 1000 +
    parseInt(frac.padEnd(3, '0').slice(0, 3), 10)
  );
}

function splitSpeaker(raw: string): { speaker: string | null; text: string } {
  const voice = VOICE.exec(raw);
  if (voice) {
    return { speaker: voice[1].trim(), text: raw.slice(voice[0].length).replace(TAGS, '').trim() };
  }
  const clean = raw.replace(TAGS, '');
  const firstLineEnd = clean.indexOf('\n');
  const first = firstLineEnd === -1 ? clean : clean.slice(0, firstLineEnd);
  const caps = CAPS_PREFIX.exec(first);
  if (caps) {
    const rest = clean.slice(caps[0].length).trim();
    return { speaker: caps[1].trim(), text: rest };
  }
  return { speaker: null, text: clean.trim() };
}

/**
 * Parse SRT / WebVTT / SBV text into cues. Never throws — unparseable blocks are
 * skipped, and an unrecognised file yields an empty list (the viewer then shows
 * the raw text instead of pretending).
 */
export function parseSubtitleText(source: string): SubtitleCue[] {
  const text = source.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n');
  const blocks = text.split(/\n{2,}/);
  const cues: SubtitleCue[] = [];
  for (const block of blocks) {
    const lines = block.split('\n').filter((l) => l.length > 0);
    if (lines.length === 0) continue;
    let timeLine = -1;
    let startMs = 0;
    let endMs = 0;
    for (let i = 0; i < Math.min(lines.length, 2); i += 1) {
      const arrow = TS_ARROW.exec(lines[i]);
      if (arrow) {
        startMs = toMs(arrow[1], arrow[2], arrow[3], arrow[4]);
        endMs = toMs(arrow[5], arrow[6], arrow[7], arrow[8]);
        timeLine = i;
        break;
      }
      const sbv = TS_SBV.exec(lines[i]);
      if (sbv) {
        startMs = (+sbv[1] * 3600 + +sbv[2] * 60 + +sbv[3]) * 1000 + +sbv[4];
        endMs = (+sbv[5] * 3600 + +sbv[6] * 60 + +sbv[7]) * 1000 + +sbv[8];
        timeLine = i;
        break;
      }
    }
    if (timeLine === -1 || !(endMs > startMs)) continue;
    const { speaker, text: body } = splitSpeaker(lines.slice(timeLine + 1).join('\n'));
    if (!body) continue;
    cues.push({
      id: `proxy-${cues.length}`,
      startMs,
      endMs,
      text: body,
      speaker,
      index: cues.length,
    });
  }
  return sortCues(cues);
}

// ---------------------------------------------------------------------------
// Lookup + navigation
// ---------------------------------------------------------------------------

/** Index of the cue active at `ms`, else the last cue that started before it (-1 if none). */
export function activeCueIndex(cues: readonly SubtitleCue[], ms: number): number {
  let lo = 0;
  let hi = cues.length - 1;
  let candidate = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (cues[mid].startMs <= ms) {
      candidate = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return candidate;
}

/** The cue strictly containing `ms`, or null when between cues. */
export function cueAt(cues: readonly SubtitleCue[], ms: number): SubtitleCue | null {
  const i = activeCueIndex(cues, ms);
  if (i < 0) return null;
  const c = cues[i];
  return ms >= c.startMs && ms < c.endMs ? c : null;
}

export function nextCueStart(cues: readonly SubtitleCue[], ms: number): number | null {
  const i = activeCueIndex(cues, ms);
  const next = cues[i + 1];
  return next ? next.startMs : null;
}

export function prevCueStart(cues: readonly SubtitleCue[], ms: number): number | null {
  const i = activeCueIndex(cues, ms);
  if (i < 0) return null;
  // If we are already sitting on a cue's start, go to the one before it.
  const target = cues[i].startMs === ms ? cues[i - 1] : cues[i];
  return target ? target.startMs : null;
}

export function totalDurationMs(cues: readonly SubtitleCue[]): number {
  return cues.reduce((max, c) => Math.max(max, c.endMs), 0);
}

// ---------------------------------------------------------------------------
// Speakers
// ---------------------------------------------------------------------------

export function speakerLegend(cues: readonly SubtitleCue[]): SpeakerLegendEntry[] {
  const counts = new Map<string, number>();
  for (const c of cues) {
    if (c.speaker) counts.set(c.speaker, (counts.get(c.speaker) ?? 0) + 1);
  }
  return [...counts.entries()]
    .map(([speaker, cueCount]) => ({ speaker, cueCount }))
    .sort((a, b) => b.cueCount - a.cueCount || a.speaker.localeCompare(b.speaker));
}

/** Consecutive cues by the same speaker form one "turn" (for grouping/headers). */
export function isTurnStart(cues: readonly SubtitleCue[], index: number): boolean {
  if (index === 0) return true;
  return (cues[index].speaker ?? null) !== (cues[index - 1].speaker ?? null);
}

// ---------------------------------------------------------------------------
// Timeline geometry
// ---------------------------------------------------------------------------

export function msToFraction(ms: number, durationMs: number): number {
  if (durationMs <= 0) return 0;
  return Math.min(1, Math.max(0, ms / durationMs));
}

export function fractionToMs(fraction: number, durationMs: number): number {
  return Math.round(Math.min(1, Math.max(0, fraction)) * durationMs);
}

/** Ruler tick spacing that yields ~6–12 labelled ticks for the duration. */
export function rulerStepMs(durationMs: number): number {
  const steps = [
    1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000, 600000, 900000, 1800000,
  ];
  for (const step of steps) {
    if (durationMs / step <= 12) return step;
  }
  return 3600000;
}

export function formatCueTime(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const milli = Math.max(0, Math.floor(ms % 1000));
  const core = `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${String(milli).padStart(3, '0')}`;
  return h > 0 ? `${h}:${core}` : core;
}

// ---------------------------------------------------------------------------
// Validation summary (the subtitle.summary asset-grain block)
// ---------------------------------------------------------------------------

export type FindingSeverity = 'error' | 'warning';

export interface SubtitleFinding {
  severity: FindingSeverity;
  code: string;
  /** 0-based source cue index. */
  cue: number;
  atMs: number;
  message: string;
}

export interface SubtitleSummary {
  validationStatus: 'ok' | 'warnings' | 'errors';
  errorCount: number;
  warningCount: number;
  cueCount: number | null;
  durationMs: number | null;
  speakerCount: number | null;
  language: string | null;
  findings: SubtitleFinding[];
}

const STATUSES = new Set(['ok', 'warnings', 'errors']);

function asNumber(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

/**
 * Read the `subtitle.summary` namespace value defensively. Returns null when the
 * asset has no summary (pipeline not run) or the value is not the shape the block
 * declares — the viewer then simply shows no strip.
 */
export function parseSubtitleSummary(value: unknown): SubtitleSummary | null {
  if (!value || typeof value !== 'object') return null;
  const v = value as Record<string, unknown>;
  const status = typeof v.validationStatus === 'string' ? v.validationStatus : null;
  if (!status || !STATUSES.has(status)) return null;
  const findings: SubtitleFinding[] = [];
  if (Array.isArray(v.findings)) {
    for (const f of v.findings) {
      if (!f || typeof f !== 'object') continue;
      const r = f as Record<string, unknown>;
      const severity =
        r.severity === 'error' ? 'error' : r.severity === 'warning' ? 'warning' : null;
      const cue = asNumber(r.cue);
      const atMs = asNumber(r.atMs);
      if (!severity || cue === null || atMs === null) continue;
      findings.push({
        severity,
        code: typeof r.code === 'string' ? r.code : 'unknown',
        cue,
        atMs,
        message: typeof r.message === 'string' ? r.message : '',
      });
    }
  }
  return {
    validationStatus: status as SubtitleSummary['validationStatus'],
    errorCount: asNumber(v.errorCount) ?? findings.filter((f) => f.severity === 'error').length,
    warningCount:
      asNumber(v.warningCount) ?? findings.filter((f) => f.severity === 'warning').length,
    cueCount: asNumber(v.cueCount),
    durationMs: asNumber(v.durationMs),
    speakerCount: asNumber(v.speakerCount),
    language: typeof v.language === 'string' ? v.language : null,
    findings,
  };
}

export interface FindingGroup {
  code: string;
  /** `error` when any occurrence is an error, so the chip takes the louder colour. */
  severity: FindingSeverity;
  count: number;
  /** Occurrences in time order — what "next occurrence" steps through. */
  items: SubtitleFinding[];
  sampleMessage: string;
}

/**
 * Collapse findings to one entry per code, errors first then by frequency.
 *
 * A real broadcast deliverable carries hundreds of findings (360 reading-speed warnings
 * on one 70-minute episode), so the strip shows codes with counts rather than a chip per
 * occurrence.
 */
export function groupFindings(findings: readonly SubtitleFinding[] | undefined): FindingGroup[] {
  const byCode = new Map<string, FindingGroup>();
  for (const f of findings ?? []) {
    const g = byCode.get(f.code);
    if (!g) {
      byCode.set(f.code, {
        code: f.code,
        severity: f.severity,
        count: 1,
        items: [f],
        sampleMessage: f.message,
      });
      continue;
    }
    g.count += 1;
    g.items.push(f);
    if (f.severity === 'error') g.severity = 'error';
  }
  for (const g of byCode.values()) g.items.sort((a, b) => a.atMs - b.atMs);
  return [...byCode.values()].sort(
    (a, b) =>
      Number(b.severity === 'error') - Number(a.severity === 'error') ||
      b.count - a.count ||
      a.code.localeCompare(b.code)
  );
}

/** Minimum gap between two painted warning ticks, as a fraction of the timeline. */
const TICK_MIN_GAP = 0.004;

/**
 * Thin findings for the timeline: every error, and warnings only when far enough from the
 * last painted one. Unthinned, a file with 360 warnings paints a solid band that says
 * nothing about where the problems are.
 */
export function thinFindings(
  findings: readonly SubtitleFinding[] | undefined,
  durationMs: number
): SubtitleFinding[] {
  if (!findings?.length) return [];
  const sorted = [...findings].sort((a, b) => a.atMs - b.atMs);
  const out: SubtitleFinding[] = [];
  let lastWarning = -Infinity;
  for (const f of sorted) {
    if (f.severity === 'error') {
      out.push(f);
      continue;
    }
    const at = msToFraction(f.atMs, durationMs);
    if (at - lastWarning >= TICK_MIN_GAP) {
      out.push(f);
      lastWarning = at;
    }
  }
  return out;
}

const DASH_LINE = /^\s*[-–—]\s*/;

/**
 * Split a cue into dialogue lines when it carries a dash exchange — the CC convention
 * for two speakers in one cue (`-You got someplace to be?\n-No, no.`). Up to a fifth
 * of the cues in scripted drama are written this way. Returns null when the cue is
 * not an exchange (fewer than two dash-led lines), so callers render it as one block.
 *
 * The dash is kept: it IS the speaker mark in this convention, and the file's own
 * authoring choice. Nothing here guesses who is speaking.
 */
export function dialogueLines(text: string): string[] | null {
  const lines = text.split('\n');
  const dashed = lines.filter((l) => DASH_LINE.test(l)).length;
  if (dashed < 2) return null;
  // A continuation line (no dash) belongs to the exchange line before it.
  const out: string[] = [];
  for (const l of lines) {
    if (DASH_LINE.test(l) || out.length === 0) out.push(l.trim());
    else out[out.length - 1] += ' ' + l.trim();
  }
  return out;
}

/** Two rows within this many ms are one cue split by speaker (the parser offsets later
 *  speakers by 1 ms each so they sort in speaking order). */
const SPLIT_TOLERANCE_MS = 8;

/**
 * Every cue on screen at `ms`. Usually one; several when the parser split a
 * multi-speaker cue into one row per speaker (`Well...` / `-PATTY: Jesus.`), which all
 * cover the same span — and all of them are "the current cue" for highlighting.
 */
export function activeCues(cues: readonly SubtitleCue[], ms: number): SubtitleCue[] {
  const i = activeCueIndex(cues, ms);
  if (i < 0) return [];
  const anchor = cues[i];
  if (!(ms >= anchor.startMs && ms < anchor.endMs)) return [];
  const out = [anchor];
  for (let j = i - 1; j >= 0 && anchor.startMs - cues[j].startMs <= SPLIT_TOLERANCE_MS; j--) {
    if (ms < cues[j].endMs) out.unshift(cues[j]);
  }
  return out;
}

/** Start of the next cue GROUP after `ms` — skips the sibling rows of a split cue, so
 *  Next does not land on Patty's half of the cue Billy just opened. */
export function nextGroupStart(cues: readonly SubtitleCue[], ms: number): number | null {
  const i = activeCueIndex(cues, ms);
  const base = i < 0 ? -Infinity : cues[i].startMs;
  const next = cues.find((c, k) => k > i && c.startMs - base > SPLIT_TOLERANCE_MS);
  return next ? next.startMs : null;
}

export function prevGroupStart(cues: readonly SubtitleCue[], ms: number): number | null {
  const i = activeCueIndex(cues, ms);
  if (i < 0) return null;
  // Walk back to the first row of the current group, then one group further if we are
  // already sitting on its start.
  let g = i;
  while (g > 0 && cues[g].startMs - cues[g - 1].startMs <= SPLIT_TOLERANCE_MS) g--;
  if (cues[g].startMs >= ms - SPLIT_TOLERANCE_MS) {
    if (g === 0) return null;
    let p = g - 1;
    while (p > 0 && cues[p].startMs - cues[p - 1].startMs <= SPLIT_TOLERANCE_MS) p--;
    return cues[p].startMs;
  }
  return cues[g].startMs;
}
