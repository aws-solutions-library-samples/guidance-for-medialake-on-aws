/**
 * The Reframe editor's crop-plan model — pure, so every rule is unit-tested without a DOM.
 *
 * A crop plan is one `reframe.crop.<ratio>` segment lane: one row per span, each holding a
 * crop box in SOURCE pixels from its start until the next span starts. The editor keeps the
 * spans contiguous by construction (split and merge are the only ways to change timing),
 * which is the same rule the Asset Service enforces on save and the render node again.
 *
 * Ratio rules mirror `mediaconvert-submit`'s `normalize_ratio_key` and the Schema Service's
 * lane naming, so the editor, the save and the render agree on which lane a ratio is:
 * lowest terms (`10:14` is `5x7`), a ratio equal to a preset is the preset (`18:32` is
 * `9x16`), whole numbers 1–100 between 1:3 and 3:1, and `.` in a key becomes `_` in the
 * namespace (`1.91x1` → `reframe.crop.1_91x1`).
 */

/** Who set a span's box. `adjusted` is an inferred box a person then moved. */
export type CropSource = 'inference' | 'manual' | 'adjusted';

export interface CropBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface SourceSize {
  width: number;
  height: number;
}

export interface CropSpan {
  /** The stored segment id, when the span came from a saved version. */
  id?: string;
  startMs: number;
  endMs: number;
  box: CropBox;
  source: CropSource;
  confidence?: number | null;
}

export interface RatioSpec {
  /** Canonical key: `9x16`, `1.91x1`, `5x7`. */
  key: string;
  /** `9:16`. */
  label: string;
  /** Width ÷ height. */
  value: number;
  preset: boolean;
  /** Elemental Inference smart crop supports width ≤ height only. */
  smartCrop: boolean;
}

/** The render node's preset catalog, in its order. */
export const PRESET_RATIOS: readonly RatioSpec[] = [
  { key: '9x16', label: '9:16', value: 9 / 16, preset: true, smartCrop: true },
  { key: '4x5', label: '4:5', value: 4 / 5, preset: true, smartCrop: true },
  { key: '3x4', label: '3:4', value: 3 / 4, preset: true, smartCrop: true },
  { key: '1x1', label: '1:1', value: 1, preset: true, smartCrop: true },
  { key: '2x3', label: '2:3', value: 2 / 3, preset: true, smartCrop: true },
  { key: '16x9', label: '16:9', value: 16 / 9, preset: true, smartCrop: false },
  { key: '1.91x1', label: '1.91:1', value: 1.91, preset: true, smartCrop: false },
];

export const CROP_LANE_PREFIX = 'reframe.crop.';

/** Smallest box side the editor lets a person shrink to, in source px. */
export const MIN_BOX_PX = 64;

const MAX_TERM = 100;

function gcd(a: number, b: number): number {
  return b === 0 ? a : gcd(b, a % b);
}

export class RatioError extends Error {}

/**
 * The ratio for any spelling — `W:H`, `WxH`, `W/H` — or a `RatioError` saying why not.
 * Exact for presets: `1.91:1` and `191:100` both resolve to the `1.91x1` preset.
 */
export function parseRatio(raw: string): RatioSpec {
  const text = raw.replace(/\s+/g, '').toLowerCase().replace(/[:/]/g, 'x');
  if (!text) throw new RatioError('Enter a ratio as W:H, for example 5:7.');
  const direct = PRESET_RATIOS.find((p) => p.key === text || p.key === text.replace('_', '.'));
  if (direct) return direct;
  const parts = text.split('x');
  if (parts.length !== 2 || parts.some((p) => !/^\d+(\.\d+)?$/.test(p))) {
    throw new RatioError(`“${raw}” is not W:H (for example 5:7).`);
  }
  const [wRaw, hRaw] = parts;
  const w = Number(wRaw);
  const h = Number(hRaw);
  if (!(w > 0 && h > 0)) throw new RatioError('Both sides must be positive.');
  // Preset match by value (191:100 is 1.91:1; 18:32 is 9:16).
  const byValue = PRESET_RATIOS.find((p) => Math.abs(p.value - w / h) < 1e-9);
  if (byValue) return byValue;
  if (!Number.isInteger(w) || !Number.isInteger(h)) {
    throw new RatioError('A custom ratio uses whole numbers, for example 191:100.');
  }
  if (w > MAX_TERM || h > MAX_TERM) {
    throw new RatioError(`Each side is a whole number from 1 to ${MAX_TERM}.`);
  }
  const value = w / h;
  if (value < 1 / 3 || value > 3) throw new RatioError('A custom ratio is between 1:3 and 3:1.');
  const d = gcd(w, h);
  const rw = w / d;
  const rh = h / d;
  return {
    key: `${rw}x${rh}`,
    label: `${rw}:${rh}`,
    value: rw / rh,
    preset: false,
    smartCrop: rw <= rh,
  };
}

/** `reframe.crop.<key>` with `.` → `_`: the ratio's default (unnamed) plan. */
export function laneNamespace(ratio: RatioSpec | string): string {
  const key = typeof ratio === 'string' ? parseRatio(ratio).key : ratio.key;
  return `${CROP_LANE_PREFIX}${key.replace('.', '_')}`;
}

const MAX_PLAN_NAME = 80;
const MAX_SLUG = 48;

/**
 * The namespace segment for a plan name: lowercase letters, digits and `-`. Mirrors the
 * Schema Service's `plan_name_slug`, which names the lane: `"TikTok Hero"` → `tiktok-hero`,
 * and two names that differ only in punctuation are the same plan. Empty is the ratio's
 * default plan. Throws `RatioError` for a name that cannot be a lane.
 */
export function planNameSlug(name: string): string {
  const text = name.trim();
  if (!text) return '';
  if (text.length > MAX_PLAN_NAME) {
    throw new RatioError(`A plan name is at most ${MAX_PLAN_NAME} characters.`);
  }
  let out = '';
  for (const ch of text.toLowerCase()) {
    if (/^[a-z0-9]$/.test(ch)) out += ch;
    else if (out && !out.endsWith('-')) out += '-';
  }
  const slug = out
    .replace(/^-+|-+$/g, '')
    .slice(0, MAX_SLUG)
    .replace(/-+$/g, '');
  if (!slug) throw new RatioError('A plan name needs at least one letter or digit.');
  return slug;
}

/** A crop plan: a ratio and a name ('' for the ratio's default plan). */
export interface PlanRef {
  ratio: RatioSpec;
  name: string;
}

/** The lane a plan lives in: `reframe.crop.<key>` or `reframe.crop.<key>.<slug>`. */
export function planNamespace(plan: PlanRef): string {
  const slug = planNameSlug(plan.name);
  const base = laneNamespace(plan.ratio);
  return slug ? `${base}.${slug}` : base;
}

/** The ratio a lane namespace holds (named or not), or null for a non-crop lane. */
export function ratioFromNamespace(namespace: string): RatioSpec | null {
  if (!namespace.startsWith(CROP_LANE_PREFIX)) return null;
  const key = namespace.slice(CROP_LANE_PREFIX.length).split('.')[0];
  try {
    return parseRatio(key.replace('_', '.'));
  } catch {
    return null;
  }
}

/**
 * The plan a lane holds, given its marker-bar label. A named lane is labelled
 * `"9:16 · TikTok Hero"` by the Schema Service, which is where the name's own spelling
 * survives; the slug is the fallback.
 */
export function planFromLane(namespace: string, label = ''): PlanRef | null {
  const ratio = ratioFromNamespace(namespace);
  if (!ratio) return null;
  const slug = namespace.slice(CROP_LANE_PREFIX.length).split('.').slice(1).join('.');
  if (!slug) return { ratio, name: '' };
  const named = label.split(' · ').slice(1).join(' · ').trim();
  return { ratio, name: named && planNameSlug(named) === slug ? named : slug };
}

function even(n: number): number {
  const f = Math.floor(n);
  return f % 2 === 0 ? f : f - 1;
}

function clamp(n: number, lo: number, hi: number): number {
  return Math.min(Math.max(n, lo), hi);
}

/** The largest box of the ratio inside the source, even-sized, centred. */
export function fitBox(source: SourceSize, ratio: RatioSpec): CropBox {
  let width: number;
  let height: number;
  if (source.width / source.height >= ratio.value) {
    height = even(source.height);
    width = even(height * ratio.value);
  } else {
    width = even(source.width);
    height = even(width / ratio.value);
  }
  return {
    x: even((source.width - width) / 2),
    y: even((source.height - height) / 2),
    width,
    height,
  };
}

/** Keep a box inside the source (offsets even, as MediaConvert's Crop requires). */
export function clampBox(box: CropBox, source: SourceSize): CropBox {
  const width = Math.min(box.width, even(source.width));
  const height = Math.min(box.height, even(source.height));
  return {
    x: even(clamp(box.x, 0, source.width - width)),
    y: even(clamp(box.y, 0, source.height - height)),
    width,
    height,
  };
}

/** Move a box by a pixel delta, staying inside the source. */
export function moveBox(box: CropBox, dx: number, dy: number, source: SourceSize): CropBox {
  return clampBox({ ...box, x: box.x + dx, y: box.y + dy }, source);
}

/** Centre a box on a source point, staying inside the source. */
export function centreBoxAt(box: CropBox, cx: number, cy: number, source: SourceSize): CropBox {
  return clampBox({ ...box, x: cx - box.width / 2, y: cy - box.height / 2 }, source);
}

/**
 * Resize around the box's centre to a new width, keeping the ratio. The width is limited
 * so the box still fits the source at this ratio, and never shrinks below MIN_BOX_PX.
 */
export function resizeBox(
  box: CropBox,
  width: number,
  ratio: RatioSpec,
  source: SourceSize
): CropBox {
  const largest = fitBox(source, ratio);
  const minWidth = ratio.value >= 1 ? MIN_BOX_PX * ratio.value : MIN_BOX_PX;
  const w = even(clamp(width, minWidth, largest.width));
  const h = even(w / ratio.value);
  const cx = box.x + box.width / 2;
  const cy = box.y + box.height / 2;
  return clampBox({ x: cx - w / 2, y: cy - h / 2, width: w, height: h }, source);
}

/** A span's box changed: an inferred span becomes `adjusted`; others keep their source. */
export function withBox(span: CropSpan, box: CropBox): CropSpan {
  return {
    ...span,
    id: undefined,
    box,
    source: span.source === 'inference' ? 'adjusted' : span.source,
  };
}

/** A new plan: one span over the whole range with the centred box. */
export function newPlan(durationMs: number, source: SourceSize, ratio: RatioSpec): CropSpan[] {
  return [
    {
      startMs: 0,
      endMs: Math.max(1, Math.round(durationMs)),
      box: fitBox(source, ratio),
      source: 'manual',
    },
  ];
}

/**
 * The plan the editor starts from for a ratio: the saved version when there is one, else a
 * new plan (one full-length span, centred box) so a ratio with no plan opens ready to edit.
 * Null until a new plan can be made (the media's duration and size are not known yet).
 */
export function startingPlan(
  saved: { version: number | null; spans: CropSpan[] },
  durationMs: number,
  source: SourceSize | null,
  ratio: RatioSpec
): CropSpan[] | null {
  if (saved.version != null) return saved.spans;
  if (!source || !(durationMs > 0)) return null;
  return newPlan(durationMs, source, ratio);
}

/** Index of the span that contains `ms` (the last span holds its end). */
export function spanIndexAt(spans: CropSpan[], ms: number): number {
  if (spans.length === 0) return -1;
  const i = spans.findIndex((s) => ms >= s.startMs && ms < s.endMs);
  if (i >= 0) return i;
  return ms >= spans[spans.length - 1].endMs ? spans.length - 1 : 0;
}

/**
 * Split the span containing `ms` at `ms`. Both halves keep the box. `minSpanMs` (one frame)
 * stops a split that would leave a half shorter than a frame. Returns the spans unchanged
 * when the split is not possible.
 */
export function splitAt(spans: CropSpan[], ms: number, minSpanMs: number): CropSpan[] {
  const at = Math.round(ms);
  const i = spanIndexAt(spans, at);
  if (i < 0) return spans;
  const span = spans[i];
  if (at - span.startMs < minSpanMs || span.endMs - at < minSpanMs) return spans;
  const left: CropSpan = { ...span, id: undefined, endMs: at };
  const right: CropSpan = { ...span, id: undefined, startMs: at };
  return [...spans.slice(0, i), left, right, ...spans.slice(i + 1)];
}

/** Merge span `i` with the next one; the merged span keeps span `i`'s box. */
export function mergeWithNext(spans: CropSpan[], i: number): CropSpan[] {
  if (i < 0 || i >= spans.length - 1) return spans;
  const merged: CropSpan = { ...spans[i], id: undefined, endMs: spans[i + 1].endMs };
  return [...spans.slice(0, i), merged, ...spans.slice(i + 2)];
}

/**
 * The plan as the render node reads a lane version's rows (`startMs` and a `payload`), so
 * an unsaved plan renders through the same parser as a saved one.
 */
export function toRenderSpans(spans: CropSpan[], source: SourceSize) {
  return toSegmentItems(spans, source).map((item, i) => ({
    startMs: Math.round(spans[i].startMs),
    endMs: Math.round(spans[i].endMs),
    payload: item.payload,
  }));
}

/** The rows a save writes: integer milliseconds at rate 1000, so boundaries tile exactly. */
export function toSegmentItems(spans: CropSpan[], source: SourceSize) {
  return spans.map((span) => ({
    timeRange: {
      start_time: { value: Math.round(span.startMs), rate: 1000 },
      duration: { value: Math.round(span.endMs) - Math.round(span.startMs), rate: 1000 },
    },
    payload: {
      cropX: span.box.x,
      cropY: span.box.y,
      cropWidth: span.box.width,
      cropHeight: span.box.height,
      sourceWidth: source.width,
      sourceHeight: source.height,
      cropSource: span.source,
      ...(span.confidence != null ? { confidence: span.confidence } : {}),
    },
  }));
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

/** Spans from a saved lane version's rows, in time order. Rows without a box are skipped. */
export function fromSegmentItems(
  rows: { id: string; startMs: number; endMs: number; payload: Record<string, unknown> }[]
): CropSpan[] {
  return [...rows]
    .sort((a, b) => a.startMs - b.startMs)
    .flatMap((row) => {
      const p = row.payload;
      const x = num(p.cropX);
      const y = num(p.cropY);
      const width = num(p.cropWidth);
      const height = num(p.cropHeight);
      if (x == null || y == null || width == null || height == null) return [];
      const raw = p.cropSource;
      const source: CropSource =
        raw === 'inference' || raw === 'adjusted' || raw === 'manual' ? raw : 'manual';
      return [
        {
          id: row.id,
          startMs: row.startMs,
          endMs: row.endMs,
          box: { x, y, width, height },
          source,
          confidence: num(p.confidence),
        },
      ];
    });
}

/** The source size a saved plan was drawn on (first row), if it says. */
export function sourceSizeOf(rows: { payload: Record<string, unknown> }[]): SourceSize | null {
  const p = rows[0]?.payload;
  const width = num(p?.sourceWidth);
  const height = num(p?.sourceHeight);
  return width && height ? { width, height } : null;
}

/** Whether two plans would save to the same rows (dirty check). */
export function samePlan(a: CropSpan[], b: CropSpan[]): boolean {
  if (a.length !== b.length) return false;
  return a.every((s, i) => {
    const t = b[i];
    return (
      s.startMs === t.startMs &&
      s.endMs === t.endMs &&
      s.source === t.source &&
      s.box.x === t.box.x &&
      s.box.y === t.box.y &&
      s.box.width === t.box.width &&
      s.box.height === t.box.height
    );
  });
}
