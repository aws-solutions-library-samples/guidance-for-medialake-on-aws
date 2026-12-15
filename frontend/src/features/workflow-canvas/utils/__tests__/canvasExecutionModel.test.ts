/**
 * canvasExecutionModel — Unit Tests (mode/chrome, styling, hydrate, banner, live, gates).
 */

import { describe, it, expect } from 'vitest';
import {
  chromeForMode,
  nodeStyle,
  offPathTreatment,
  edgeStyle,
  hydrateAsRan,
  canInspectNode,
  applyLiveNodeEvent,
  modeBanner,
  meetsContrast,
  motionEnabled,
  AA_TEXT_RATIO,
  buildWaveGroupBoxes,
  waveNumberFromName,
  WAVE_NODE_WIDTH,
  WAVE_NODE_HEIGHT,
  WAVE_PADDING,
  toCanvasNodeStatus,
  rootFailureStepName,
  waveStatusCounts,
  type CanvasNodeStatus,
} from '../canvasExecutionModel';

describe('7.1 mode split → chrome/lock', () => {
  it('edit shows authoring chrome, unlocked editing', () => {
    const c = chromeForMode('edit');
    expect(c.showAuthoringChrome).toBe(true);
    expect(c.editLocked).toBe(false);
    expect(c.dimScrim).toBe(false);
  });

  it('replay/live strip chrome, edit-lock, keep nav, read-only edges, no scrim', () => {
    for (const mode of ['replay', 'live'] as const) {
      const c = chromeForMode(mode);
      expect(c.showAuthoringChrome).toBe(false);
      expect(c.editLocked).toBe(true);
      expect(c.navLocked).toBe(false); // pan/zoom + node-click stay live
      expect(c.readOnlyEdges).toBe(true);
      expect(c.dimScrim).toBe(false); // banner replaces the scrim
    }
  });
});

describe('7.3 node styling (8-state + off-path)', () => {
  const ALL: CanvasNodeStatus[] = [
    'pending',
    'running',
    'succeeded',
    'failed',
    'skipped',
    'timed_out',
    'aborted',
    'reused',
  ];

  it('every state has an icon + always shows a text label (never color-only)', () => {
    for (const s of ALL) {
      const style = nodeStyle(s);
      expect(style.icon).toBeTruthy();
      expect(style.showLabel).toBe(true);
    }
  });

  it('skipped is dashed (de-emphasis, not opacity); reused has read-only tag', () => {
    expect(nodeStyle('skipped').dashed).toBe(true);
    expect(nodeStyle('reused').readOnlyTag).toBe('reused');
    // no state uses opacity for de-emphasis
    for (const s of ALL) expect(nodeStyle(s).ringClass).not.toContain('opacity');
  });

  it('off-path is dashed + label, never opacity', () => {
    const t = offPathTreatment();
    expect(t.dashed).toBe(true);
    expect(t.usesOpacity).toBe(false);
    expect(t.labelKey).toContain('NOT_TAKEN');
  });

  it('taken-path edge solid + animated only in live; unchosen dashed', () => {
    expect(edgeStyle(true, 'live')).toEqual({ dashed: false, animated: true });
    expect(edgeStyle(true, 'replay')).toEqual({ dashed: false, animated: false });
    expect(edgeStyle(false, 'live')).toEqual({ dashed: true, animated: false });
  });
});

describe('7.2 as-ran hydration', () => {
  it('maps step status onto manifest nodes; missing → pending; flags off-path', () => {
    const nodes = hydrateAsRan(
      [
        { id: 'n1', stepName: 'a' },
        { id: 'n2', stepName: 'b' },
        { id: 'n3', stepName: 'c' }, // no step record → pending
      ],
      [
        { stepName: 'a', status: 'succeeded' },
        { stepName: 'b', status: 'skipped' },
      ],
      new Set(['a']) // only 'a' on the taken path
    );
    expect(nodes.find((n) => n.id === 'n1')).toMatchObject({
      status: 'succeeded',
      onTakenPath: true,
    });
    expect(nodes.find((n) => n.id === 'n2')).toMatchObject({
      status: 'skipped',
      onTakenPath: false,
    });
    expect(nodes.find((n) => n.id === 'n3')).toMatchObject({ status: 'pending' });
  });
});

describe('7.4 mode banner', () => {
  it('no banner in edit', () => {
    expect(modeBanner('edit')).toBeNull();
  });
  it('replay banner carries as-ran + current version', () => {
    const b = modeBanner('replay', { asRan: 12, current: 14 })!;
    expect(b.labelKey).toContain('REPLAY');
    expect(b.asRanVersion).toBe(12);
    expect(b.currentVersion).toBe(14);
    expect(b.showReadOnlyLock).toBe(true);
  });
  it('live banner', () => {
    expect(modeBanner('live')!.labelKey).toContain('LIVE');
  });
});

describe('7.5 node inspection gating', () => {
  it('full lens can inspect; asset lens cannot', () => {
    expect(canInspectNode('full')).toBe(true);
    expect(canInspectNode('asset')).toBe(false);
  });
});

describe('7.6 live transition', () => {
  it('applies a live node event keyed by stepName', () => {
    const nodes = [
      { id: 'n1', stepName: 'a', status: 'running' as CanvasNodeStatus, onTakenPath: true },
      { id: 'n2', stepName: 'b', status: 'pending' as CanvasNodeStatus, onTakenPath: true },
    ];
    const next = applyLiveNodeEvent(nodes, { stepName: 'a', status: 'succeeded' });
    expect(next[0].status).toBe('succeeded');
    expect(next[1].status).toBe('pending');
  });
});

describe('7.7 contrast + reduced motion', () => {
  it('enforces AA thresholds', () => {
    expect(meetsContrast(AA_TEXT_RATIO, 'text')).toBe(true);
    expect(meetsContrast(4.4, 'text')).toBe(false); // the known running-pill risk
    expect(meetsContrast(3.0, 'nontext')).toBe(true);
    expect(meetsContrast(2.9, 'nontext')).toBe(false);
  });
  it('reduced motion disables all canvas motion', () => {
    expect(motionEnabled(true)).toBe(false);
    expect(motionEnabled(false)).toBe(true);
  });
});

describe('wave group boxes (synthetic Parallel containers)', () => {
  const nodes = [
    { id: 'n1', position: { x: 0, y: 0 }, alias: 'image_metadata' },
    { id: 'n2', position: { x: 300, y: 0 }, alias: 'image_proxy' },
    { id: 'n3', position: { x: 300, y: 200 }, alias: 'write_technical_metadata' },
  ];

  it('bounds member nodes with padding and a parsed wave number', () => {
    const boxes = buildWaveGroupBoxes(
      [
        {
          stepName: 'Wave_1',
          isWave: true,
          waveMembers: ['image_proxy', 'write_technical_metadata'],
          status: 'succeeded',
        },
      ],
      nodes
    );
    expect(boxes).toHaveLength(1);
    const box = boxes[0];
    expect(box.waveNumber).toBe('1');
    expect(box.status).toBe('succeeded');
    expect(box.memberIds).toHaveLength(2);
    // min corner: (300,0) minus padding; extent covers both nodes + footprint.
    expect(box.position).toEqual({ x: 300 - WAVE_PADDING, y: -WAVE_PADDING });
    expect(box.width).toBe(WAVE_NODE_WIDTH + 2 * WAVE_PADDING);
    expect(box.height).toBe(200 + WAVE_NODE_HEIGHT + 2 * WAVE_PADDING);
  });

  it('skips waves whose members cannot be resolved to at least two nodes', () => {
    const boxes = buildWaveGroupBoxes(
      [
        { stepName: 'Wave_1', isWave: true, waveMembers: ['missing', 'image_proxy'] },
        { stepName: 'Wave_2', isWave: true, waveMembers: [] },
        { stepName: 'image_metadata' }, // not a wave at all
      ],
      nodes
    );
    expect(boxes).toHaveLength(0);
  });

  it('parses collision-suffixed wave names and passes raw names through', () => {
    expect(waveNumberFromName('Wave_2')).toBe('2');
    expect(waveNumberFromName('Wave_1_2')).toBe('1');
    expect(waveNumberFromName('CustomGroup')).toBeNull();
  });
});

describe('run outcome on the canvas node', () => {
  it('keeps stopped, timed-out and skipped apart from failed', () => {
    // The whole point: a sibling Step Functions stopped is not a second failure.
    expect(toCanvasNodeStatus('failed')).toBe('error');
    expect(toCanvasNodeStatus('aborted')).toBe('aborted');
    expect(toCanvasNodeStatus('timed_out')).toBe('timed_out');
    expect(toCanvasNodeStatus('skipped')).toBe('skipped');
  });

  it('maps the rest onto the authoring vocabulary', () => {
    expect(toCanvasNodeStatus('running')).toBe('running');
    expect(toCanvasNodeStatus('succeeded')).toBe('success');
    expect(toCanvasNodeStatus('reused')).toBe('success');
    expect(toCanvasNodeStatus('pending')).toBe('idle');
    expect(toCanvasNodeStatus(undefined)).toBe('idle');
    expect(toCanvasNodeStatus('something-new')).toBe('idle');
  });
});

describe('rootFailureStepName', () => {
  const parallel = [
    { stepName: 'Wave_2', status: 'failed', isWave: true, endTime: '2026-08-08T10:00:05Z' },
    { stepName: 'a', status: 'failed', endTime: '2026-08-08T10:00:05Z' },
    { stepName: 'b', status: 'aborted', endTime: '2026-08-08T10:00:05Z' },
    { stepName: 'c', status: 'succeeded', endTime: '2026-08-08T10:00:03Z' },
  ];

  it('names the failed step, never a stopped sibling or the wave around it', () => {
    expect(rootFailureStepName(parallel)).toBe('a');
  });

  it('prefers the state the execution record names', () => {
    const two = [
      { stepName: 'first', status: 'failed', endTime: '2026-08-08T10:00:01Z' },
      { stepName: 'named', status: 'failed', endTime: '2026-08-08T10:00:09Z' },
    ];
    expect(rootFailureStepName(two, 'named')).toBe('named');
  });

  it('ignores a named state that did not fail and takes the earliest failure', () => {
    const two = [
      { stepName: 'late', status: 'failed', endTime: '2026-08-08T10:00:09Z' },
      { stepName: 'early', status: 'timed_out', endTime: '2026-08-08T10:00:01Z' },
      { stepName: 'no_end', status: 'failed' },
    ];
    expect(rootFailureStepName(two, 'Wave_2')).toBe('early');
  });

  it('is undefined when nothing failed', () => {
    expect(rootFailureStepName([{ stepName: 'ok', status: 'succeeded' }])).toBeUndefined();
    expect(rootFailureStepName([{ stepName: 'b', status: 'aborted' }])).toBeUndefined();
  });
});

describe('waveStatusCounts', () => {
  it('counts only the endings worth a label', () => {
    expect(waveStatusCounts(['error', 'aborted', 'aborted', 'success', 'idle', undefined])).toEqual(
      { failed: 1, timedOut: 0, aborted: 2 }
    );
    expect(waveStatusCounts(['timed_out'])).toEqual({ failed: 0, timedOut: 1, aborted: 0 });
    expect(waveStatusCounts([])).toEqual({ failed: 0, timedOut: 0, aborted: 0 });
  });
});
