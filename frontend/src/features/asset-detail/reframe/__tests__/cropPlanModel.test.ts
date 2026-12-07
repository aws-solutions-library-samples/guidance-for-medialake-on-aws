import { describe, expect, it } from 'vitest';

import {
  PRESET_RATIOS,
  RatioError,
  clampBox,
  fitBox,
  fromSegmentItems,
  laneNamespace,
  mergeWithNext,
  moveBox,
  newPlan,
  planFromLane,
  planNameSlug,
  planNamespace,
  startingPlan,
  toRenderSpans,
  parseRatio,
  ratioFromNamespace,
  resizeBox,
  samePlan,
  spanIndexAt,
  splitAt,
  toSegmentItems,
  withBox,
  type CropSpan,
} from '../cropPlanModel';

const HD = { width: 1920, height: 1080 };
const r916 = parseRatio('9:16');

describe('parseRatio', () => {
  it.each([
    ['9:16', '9x16'],
    ['18:32', '9x16'],
    ['1.91:1', '1.91x1'],
    ['191:100', '1.91x1'],
    ['10:14', '5x7'],
    [' 5 : 7 ', '5x7'],
    ['21/9', '7x3'],
  ])('%s is %s', (raw, key) => {
    expect(parseRatio(raw).key).toBe(key);
  });

  it.each(['', 'wide', '5:0', '101:100', '1:4', '4:1', '1.5:1'])('refuses %s', (raw) => {
    expect(() => parseRatio(raw)).toThrow(RatioError);
  });

  it('marks smart crop by shape', () => {
    expect(parseRatio('5:7').smartCrop).toBe(true);
    expect(parseRatio('7:3').smartCrop).toBe(false);
    expect(PRESET_RATIOS.filter((p) => p.smartCrop).map((p) => p.key)).toEqual([
      '9x16',
      '4x5',
      '3x4',
      '1x1',
      '2x3',
    ]);
  });
});

describe('lane namespaces', () => {
  it('replaces the dot and round-trips', () => {
    expect(laneNamespace('1.91:1')).toBe('reframe.crop.1_91x1');
    expect(laneNamespace(parseRatio('10:14'))).toBe('reframe.crop.5x7');
    expect(ratioFromNamespace('reframe.crop.1_91x1')?.key).toBe('1.91x1');
    expect(ratioFromNamespace('video.shots')).toBeNull();
  });
});

describe('box geometry', () => {
  it('fits the largest even box of the ratio, centred', () => {
    expect(fitBox(HD, r916)).toEqual({ x: 656, y: 0, width: 606, height: 1080 });
    expect(fitBox(HD, parseRatio('16:9'))).toEqual({ x: 0, y: 0, width: 1920, height: 1080 });
    const tall = fitBox({ width: 1080, height: 1920 }, parseRatio('1:1'));
    expect(tall).toEqual({ x: 0, y: 420, width: 1080, height: 1080 });
  });

  it('keeps moves inside the source with even offsets', () => {
    const box = fitBox(HD, r916);
    expect(moveBox(box, 5000, 0, HD).x).toBe(1920 - 606);
    expect(moveBox(box, -5000, 0, HD).x).toBe(0);
    expect(moveBox(box, 3, 0, HD).x % 2).toBe(0);
    expect(clampBox({ x: -10, y: -10, width: 400, height: 400 }, HD)).toMatchObject({ x: 0, y: 0 });
  });

  it('resizes around the centre, keeping the ratio and limits', () => {
    const box = fitBox(HD, r916);
    const small = resizeBox(box, 300, r916, HD);
    expect(small.width).toBe(300);
    expect(Math.abs(small.width / small.height - 9 / 16)).toBeLessThan(0.01);
    expect(small.x + small.width / 2).toBeCloseTo(box.x + box.width / 2, -1);
    expect(resizeBox(box, 5000, r916, HD).width).toBe(606);
    expect(resizeBox(box, 1, r916, HD).width).toBeGreaterThanOrEqual(64);
  });
});

describe('span editing', () => {
  const plan = (): CropSpan[] => newPlan(10_000, HD, r916);

  it('starts with one manual span over the whole range', () => {
    expect(plan()).toEqual([
      { startMs: 0, endMs: 10_000, box: fitBox(HD, r916), source: 'manual' },
    ]);
  });

  it('splits at the playhead and refuses sub-frame halves', () => {
    const split = splitAt(plan(), 4000, 40);
    expect(split.map((s) => [s.startMs, s.endMs])).toEqual([
      [0, 4000],
      [4000, 10_000],
    ]);
    expect(splitAt(split, 4020, 40)).toBe(split);
    expect(splitAt(split, 9990, 40)).toBe(split);
  });

  it('merges with the next span, keeping the first box', () => {
    const split = splitAt(plan(), 4000, 40);
    const moved = [split[0], withBox(split[1], moveBox(split[1].box, -200, 0, HD))];
    const merged = mergeWithNext(moved, 0);
    expect(merged).toHaveLength(1);
    expect(merged[0]).toMatchObject({ startMs: 0, endMs: 10_000, box: split[0].box });
    expect(mergeWithNext(merged, 0)).toBe(merged);
  });

  it('marks an inferred span adjusted when its box moves', () => {
    const span: CropSpan = {
      id: 's1',
      startMs: 0,
      endMs: 10,
      box: fitBox(HD, r916),
      source: 'inference',
    };
    const moved = withBox(span, moveBox(span.box, 100, 0, HD));
    expect(moved.source).toBe('adjusted');
    expect(moved.id).toBeUndefined();
    expect(withBox({ ...span, source: 'manual' }, span.box).source).toBe('manual');
  });

  it('finds the span at a time', () => {
    const split = splitAt(plan(), 4000, 40);
    expect(spanIndexAt(split, 0)).toBe(0);
    expect(spanIndexAt(split, 4000)).toBe(1);
    expect(spanIndexAt(split, 10_000)).toBe(1);
  });
});

describe('rows', () => {
  it('round-trips spans through segment items', () => {
    const spans = splitAt(newPlan(10_000, HD, r916), 4000, 40);
    const items = toSegmentItems(spans, HD);
    expect(items[1].timeRange).toEqual({
      start_time: { value: 4000, rate: 1000 },
      duration: { value: 6000, rate: 1000 },
    });
    expect(items[0].payload).toMatchObject({ sourceWidth: 1920, cropSource: 'manual' });
    const rows = items.map((item, i) => ({
      id: `r${i}`,
      startMs: item.timeRange.start_time.value,
      endMs: item.timeRange.start_time.value + item.timeRange.duration.value,
      payload: item.payload,
    }));
    const back = fromSegmentItems([rows[1], rows[0]]);
    expect(samePlan(back, spans)).toBe(true);
    expect(back[0].id).toBe('r0');
  });

  it('skips rows with no box', () => {
    expect(fromSegmentItems([{ id: 'x', startMs: 0, endMs: 1, payload: { label: 'hi' } }])).toEqual(
      []
    );
  });
});

import { isDraftPending } from '../useReframeEditor';

describe('isDraftPending', () => {
  it('is a draft only when newer than the approved version', () => {
    expect(isDraftPending(1, null)).toBe(true);
    expect(isDraftPending(3, 2)).toBe(true);
    // After approving v2 the candidate alias still names v1 (or v2): nothing to approve.
    expect(isDraftPending(1, 2)).toBe(false);
    expect(isDraftPending(2, 2)).toBe(false);
    expect(isDraftPending(null, 2)).toBe(false);
  });
});

describe('startingPlan', () => {
  const HD = { width: 1280, height: 720 };
  const ratio = parseRatio('9:16');
  const saved = newPlan(10_000, HD, ratio).map((s) => ({ ...s, box: { ...s.box, x: 100 } }));

  it('is the saved version when the ratio has a plan', () => {
    expect(startingPlan({ version: 3, spans: saved }, 18_680, HD, ratio)).toBe(saved);
  });

  it('is a new full-length plan with a centred box when it has none', () => {
    expect(startingPlan({ version: null, spans: [] }, 18_680, HD, ratio)).toEqual(
      newPlan(18_680, HD, ratio)
    );
  });

  it('waits for the media duration and size before making one', () => {
    expect(startingPlan({ version: null, spans: [] }, 0, HD, ratio)).toBeNull();
    expect(startingPlan({ version: null, spans: [] }, 18_680, null, ratio)).toBeNull();
  });
});

describe('named plans', () => {
  const r916 = parseRatio('9:16');

  it.each([
    ['TikTok', 'tiktok'],
    ['  TikTok Hero  ', 'tiktok-hero'],
    ['Reels / Stories #2', 'reels-stories-2'],
    ['café crème', 'caf-cr-me'],
    ['', ''],
  ])('slugs %j as the Schema Service does (%j)', (name, slug) => {
    expect(planNameSlug(name)).toBe(slug);
  });

  it('refuses a name that cannot be a lane', () => {
    expect(() => planNameSlug('!!!')).toThrow(/letter or digit/);
    expect(() => planNameSlug('x'.repeat(81))).toThrow(/at most 80/);
  });

  it('puts a named plan in its own lane', () => {
    expect(planNamespace({ ratio: r916, name: '' })).toBe('reframe.crop.9x16');
    expect(planNamespace({ ratio: r916, name: 'TikTok Hero' })).toBe(
      'reframe.crop.9x16.tiktok-hero'
    );
    expect(planNamespace({ ratio: parseRatio('1.91:1'), name: 'Banner' })).toBe(
      'reframe.crop.1_91x1.banner'
    );
  });

  it('reads the ratio of a named lane', () => {
    expect(ratioFromNamespace('reframe.crop.9x16.tiktok')?.key).toBe('9x16');
    expect(ratioFromNamespace('reframe.crop.1_91x1.banner')?.key).toBe('1.91x1');
    expect(ratioFromNamespace('audio.transcript')).toBeNull();
  });

  it('takes the name from the lane label, else the slug', () => {
    expect(planFromLane('reframe.crop.9x16.tiktok-hero', '9:16 · TikTok Hero')).toEqual({
      ratio: r916,
      name: 'TikTok Hero',
    });
    expect(planFromLane('reframe.crop.9x16.tiktok-hero', 'Some other label')?.name).toBe(
      'tiktok-hero'
    );
    expect(planFromLane('reframe.crop.9x16', 'Reframe crop 9:16')?.name).toBe('');
  });
});

describe('toRenderSpans', () => {
  it('is the lane read shape the render node parses', () => {
    const source = { width: 1280, height: 720 };
    const spans = newPlan(18_680.4, source, parseRatio('9:16'));
    const [row] = toRenderSpans(spans, source);
    expect(row.startMs).toBe(0);
    expect(row.endMs).toBe(18_680);
    expect(row.payload).toMatchObject({
      cropWidth: spans[0].box.width,
      cropHeight: 720,
      sourceWidth: 1280,
      sourceHeight: 720,
      cropSource: 'manual',
    });
  });
});
