/**
 * executionDetailModel — Unit Tests.
 */

import { describe, it, expect } from 'vitest';
import {
  pickAnchorStep,
  failureSummary,
  detailLens,
  lensCapabilities,
  isExecutionLive,
  displayNodeStatus,
  shouldPollTimeline,
  isTerminalNode,
  childExecutionIdForStep,
} from '../executionDetailModel';
import type { TimelineEntry } from '../../types';

function step(over: Partial<TimelineEntry>): TimelineEntry {
  return {
    executionId: 'e1',
    stepName: 's',
    attempt: 0,
    status: 'succeeded',
    attemptCount: 1,
    attempts: [],
    ...over,
  };
}

describe('5.7 failure-first', () => {
  it('anchors the failing node', () => {
    const steps = [
      step({ stepName: 'a' }),
      step({ stepName: 'boom', status: 'failed', errorType: 'E', errorMessage: 'x' }),
      step({ stepName: 'c', status: 'pending' }),
    ];
    expect(pickAnchorStep(steps)).toBe('boom');
    expect(failureSummary(steps)).toEqual({
      stepName: 'boom',
      errorType: 'E',
      errorMessage: 'x',
    });
  });

  it('anchors a timed_out node too', () => {
    expect(pickAnchorStep([step({ stepName: 't', status: 'timed_out' })])).toBe('t');
  });

  it('no anchor / summary on a clean run', () => {
    const steps = [step({ stepName: 'a' }), step({ stepName: 'b' })];
    expect(pickAnchorStep(steps)).toBeUndefined();
    expect(failureSummary(steps)).toBeNull();
  });
});

describe('5.8 asset lens', () => {
  it('pipeline read → full lens with everything', () => {
    const caps = lensCapabilities(detailLens(true));
    expect(caps.showTimeline).toBe(true);
    expect(caps.showNodeGraph).toBe(true);
    expect(caps.showCanvasReplay).toBe(true);
    expect(caps.showOtherAssetChips).toBe(true);
  });

  it('no pipeline read → asset lens hides graph/timeline/replay/other assets', () => {
    const caps = lensCapabilities(detailLens(false));
    expect(caps.showTimeline).toBe(false);
    expect(caps.showNodeGraph).toBe(false);
    expect(caps.showCanvasReplay).toBe(false);
    expect(caps.showOtherAssetChips).toBe(false);
  });
});

describe('5.9 live populate', () => {
  it('running → live + poll', () => {
    expect(isExecutionLive('running')).toBe(true);
    expect(shouldPollTimeline('running')).toBe(true);
  });

  it('terminal → not live, no poll', () => {
    expect(isExecutionLive('succeeded')).toBe(false);
    expect(shouldPollTimeline('failed')).toBe(false);
  });

  it('status-absent node renders neutral pending, not error', () => {
    expect(displayNodeStatus(undefined)).toBe('pending');
    expect(displayNodeStatus(null)).toBe('pending');
    expect(displayNodeStatus('running')).toBe('running');
  });

  it('classifies terminal node statuses', () => {
    expect(isTerminalNode('succeeded')).toBe(true);
    expect(isTerminalNode('reused')).toBe(true);
    expect(isTerminalNode('running')).toBe(false);
    expect(isTerminalNode('pending')).toBe(false);
  });
});

describe('7.6 composition drill-through', () => {
  it('prefers the structured childExecutionId field', () => {
    const s = step({ childExecutionId: 'child-abc123' });
    expect(childExecutionIdForStep(s)).toBe('child-abc123');
  });

  it('falls back to the router marker embedded in the failure cause', () => {
    const s = step({
      status: 'failed',
      errorMessage: 'Child failed: NodePermanentError [child_execution_id=child-def456]',
    });
    expect(childExecutionIdForStep(s)).toBe('child-def456');
  });

  it('returns undefined for a non-sub-pipeline step', () => {
    expect(childExecutionIdForStep(step({}))).toBeUndefined();
  });
});
