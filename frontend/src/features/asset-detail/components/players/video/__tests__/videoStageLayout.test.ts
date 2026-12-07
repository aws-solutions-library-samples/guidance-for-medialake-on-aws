import { describe, it, expect } from 'vitest';
import {
  layoutStage,
  mediaShape,
  videoAspect,
  MIN_DRAWER_HEIGHT_PX,
  MIN_VIDEO_HEIGHT_PX,
} from '../videoStageLayout';

const base = { stageWidth: 780, stageHeight: 729, handle: 10, aspect: 16 / 9 };

describe('layoutStage', () => {
  it('opens with the video at full column width and the drawer taking the rest', () => {
    const layout = layoutStage({ ...base, preferredDrawer: null }, 500)!;
    expect(layout.video.width).toBe(780);
    expect(layout.video.height).toBe(438);
    expect(layout.drawer).toBeCloseTo(729 - 10 - 780 / (16 / 9));
  });

  it('a drawer shorter than its room gives the space back, but never wider than the column', () => {
    const layout = layoutStage({ ...base, preferredDrawer: null }, 40)!;
    expect(layout.video.width).toBe(780);
  });

  it('dragging the drawer up shrinks the video, keeping its shape', () => {
    const layout = layoutStage({ ...base, preferredDrawer: 400 }, 400)!;
    expect(layout.video.height).toBe(729 - 400 - 10);
    expect(layout.video.width).toBe(Math.floor(319 * (16 / 9)));
  });

  it('clamps a dragged height so the video keeps a usable size', () => {
    const tall = layoutStage({ ...base, preferredDrawer: 5000 }, 5000)!;
    expect(tall.drawer).toBe(729 - 10 - MIN_VIDEO_HEIGHT_PX);
    const short = layoutStage({ ...base, preferredDrawer: 1 }, 1)!;
    expect(short.drawer).toBe(MIN_DRAWER_HEIGHT_PX);
  });

  it('with no drawer the video takes everything it can', () => {
    expect(layoutStage({ ...base, preferredDrawer: null }, 0)!.video.width).toBe(780);
  });

  it('waits for a measurement', () => {
    expect(layoutStage({ ...base, stageWidth: 0, preferredDrawer: null }, 0)).toBeNull();
  });
});

describe('videoAspect', () => {
  it('reads the picture shape, else 16:9', () => {
    expect(videoAspect({ width: 1080, height: 1920 })).toBeCloseTo(0.5625);
    expect(videoAspect({})).toBeCloseTo(16 / 9);
  });

  it('reads a loaded video element shape, and nothing before it knows its size', () => {
    expect(mediaShape(1080, 1920)).toBe(0.5625);
    expect(mediaShape(1080, 1512)).toBe(0.7143);
    expect(mediaShape(0, 0)).toBeNull();
  });

  it('a portrait picture is height-limited and keeps its shape', () => {
    const layout = layoutStage({ ...base, aspect: 9 / 16, preferredDrawer: null }, 0);
    expect(layout?.video.height).toBe(base.stageHeight);
    expect(layout?.video.width).toBe(Math.floor(base.stageHeight * (9 / 16)));
  });
});
