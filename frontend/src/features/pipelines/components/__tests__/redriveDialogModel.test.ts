/**
 * redriveDialogModel — Unit Tests.
 */

import { describe, it, expect } from 'vitest';
import {
  redriveRadioCards,
  rerunOptions,
  bulkPreflight,
  withinRedriveWindow,
  MAX_BULK,
} from '../redriveDialogModel';
import type { Execution, ExecutionStatus } from '../../types';

const DAY = 24 * 60 * 60 * 1000;

function exec(id: string, status: ExecutionStatus): Execution {
  return {
    executionId: id,
    pipelineId: 'p',
    pipelineName: 'P',
    status,
    startTime: '',
  } as Execution;
}

describe('8.4 radio cards', () => {
  it('failed in window: resume enabled + rerun enabled', () => {
    const cards = redriveRadioCards('failed', 1 * DAY);
    expect(cards.find((c) => c.mode === 'resume')!.enabled).toBe(true);
    expect(cards.find((c) => c.mode === 'rerun')!.enabled).toBe(true);
  });

  it('failed outside window: resume disabled with reason', () => {
    const resume = redriveRadioCards('failed', 20 * DAY).find((c) => c.mode === 'resume')!;
    expect(resume.enabled).toBe(false);
    expect(resume.disabledReasonKey).toContain('RESUME_OUT_OF_WINDOW');
  });

  it('succeeded: resume disabled (not eligible), rerun enabled', () => {
    const cards = redriveRadioCards('succeeded', 1 * DAY);
    const resume = cards.find((c) => c.mode === 'resume')!;
    expect(resume.enabled).toBe(false);
    expect(resume.disabledReasonKey).toContain('RESUME_NOT_ELIGIBLE');
    expect(cards.find((c) => c.mode === 'rerun')!.enabled).toBe(true);
  });

  it('each card states its identity consequence', () => {
    const cards = redriveRadioCards('failed', 1 * DAY);
    expect(cards.find((c) => c.mode === 'resume')!.consequenceKey).toContain('RESUME_CONSEQUENCE');
    expect(cards.find((c) => c.mode === 'rerun')!.consequenceKey).toContain('RERUN_CONSEQUENCE');
  });

  it('window helper', () => {
    expect(withinRedriveWindow(13 * DAY)).toBe(true);
    expect(withinRedriveWindow(15 * DAY)).toBe(false);
  });
});

describe('8.2/8.4 rerun options', () => {
  it('shows the definition picker on rerun', () => {
    expect(rerunOptions('failed', 12, 12).showDefinitionPicker).toBe(true);
  });

  it('shows diff warning only when versions differ', () => {
    expect(rerunOptions('failed', 12, 14).showDiffWarning).toBe(true);
    expect(rerunOptions('failed', 12, 12).showDiffWarning).toBe(false);
  });

  it('shows succeeded caution only for succeeded', () => {
    expect(rerunOptions('succeeded', 1, 1).showSucceededCaution).toBe(true);
    expect(rerunOptions('failed', 1, 1).showSucceededCaution).toBe(false);
  });
});

describe('8.5 bulk pre-flight', () => {
  it('separates eligible from skipped with grouped reasons + cap', () => {
    const many = Array.from({ length: 103 }, (_, i) => exec(`e${i}`, 'failed'));
    many.push(exec('r1', 'running'));
    const pf = bulkPreflight(many);
    expect(pf.eligible).toHaveLength(MAX_BULK);
    // 3 over cap + 1 running
    expect(pf.skipGroups['PIPELINES.EXECUTIONS.REDRIVE.SKIP_CAP']).toBe(3);
    expect(pf.skipGroups['PIPELINES.EXECUTIONS.REDRIVE.SKIP_NOT_TERMINAL']).toBe(1);
  });

  it('all-eligible batch has no skips', () => {
    const pf = bulkPreflight([exec('e1', 'failed'), exec('e2', 'succeeded')]);
    expect(pf.eligible).toHaveLength(2);
    expect(pf.skipped).toHaveLength(0);
  });
});
