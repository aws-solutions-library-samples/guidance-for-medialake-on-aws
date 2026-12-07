/**
 * Decision-flow logic tests.
 *
 * The per-segment aggregate preview and client-side checklist gating
 * These mirror the backend and must match its rules exactly.
 */

import { describe, it, expect } from 'vitest';
import {
  aggregateSegmentStatus,
  allSegmentsDecided,
  isChecklistSatisfied,
  isSegmented,
  isTerminalStatus,
  missingRequiredChecklistItems,
  segmentDecisionTally,
} from '../decision-logic';
import type { ReviewType, SubjectDecisionState } from '../../types/review';

const seg = (decision: SubjectDecisionState['decision']): SubjectDecisionState => ({ decision });

describe('aggregateSegmentStatus', () => {
  it('all approved → approved', () => {
    expect(aggregateSegmentStatus({ a: seg('approved'), b: seg('approved') })).toBe('approved');
  });

  it('all rejected → rejected', () => {
    expect(aggregateSegmentStatus({ a: seg('rejected'), b: seg('rejected') })).toBe('rejected');
  });

  it('mixed → partially_approved', () => {
    expect(aggregateSegmentStatus({ a: seg('approved'), b: seg('rejected') })).toBe(
      'partially_approved'
    );
  });

  it('returns null while any segment is undecided (no aggregate yet)', () => {
    expect(aggregateSegmentStatus({ a: seg('approved'), b: seg('undecided') })).toBeNull();
  });

  it('returns null for an empty map', () => {
    expect(aggregateSegmentStatus({})).toBeNull();
  });
});

describe('segmentDecisionTally + allSegmentsDecided', () => {
  it('counts by decision', () => {
    const tally = segmentDecisionTally({
      a: seg('approved'),
      b: seg('rejected'),
      c: seg('approved'),
    });
    expect(tally).toEqual({ undecided: 0, approved: 2, rejected: 1 });
  });

  it('allSegmentsDecided is false while any is undecided', () => {
    expect(allSegmentsDecided({ a: seg('approved'), b: seg('undecided') })).toBe(false);
    expect(allSegmentsDecided({ a: seg('approved'), b: seg('rejected') })).toBe(true);
    expect(allSegmentsDecided({})).toBe(false);
  });
});

const reviewType = (overrides: Partial<ReviewType> = {}): ReviewType => ({
  typeId: 'general',
  tenantId: 't-1',
  name: 'General',
  description: '',
  defaultSlaHours: 24,
  defaultPriority: 'normal',
  allowedDecisions: ['approve', 'reject', 'request_changes'],
  requiresChecklist: true,
  checklistItems: [
    { id: 'c1', label: 'Legal ok', description: '', required: true },
    { id: 'c2', label: 'Brand ok', description: '', required: true },
    { id: 'c3', label: 'Optional', description: '', required: false },
  ],
  maxRevisionCycles: 3,
  isSystem: false,
  isActive: true,
  createdAt: '',
  updatedAt: '',
  ...overrides,
});

describe('checklist gating', () => {
  it('lists missing required items when none checked', () => {
    expect(missingRequiredChecklistItems(reviewType(), [])).toEqual(['c1', 'c2']);
  });

  it('is satisfied only when all required items are checked', () => {
    const rt = reviewType();
    expect(isChecklistSatisfied(rt, [{ itemId: 'c1', checked: true }])).toBe(false);
    expect(
      isChecklistSatisfied(rt, [
        { itemId: 'c1', checked: true },
        { itemId: 'c2', checked: true },
      ])
    ).toBe(true);
  });

  it('optional items do not gate', () => {
    const rt = reviewType();
    const satisfied = isChecklistSatisfied(rt, [
      { itemId: 'c1', checked: true },
      { itemId: 'c2', checked: true },
      // c3 (optional) left unchecked
    ]);
    expect(satisfied).toBe(true);
  });

  it('no checklist required → always satisfied', () => {
    expect(isChecklistSatisfied(reviewType({ requiresChecklist: false }), [])).toBe(true);
    expect(isChecklistSatisfied(null, [])).toBe(true);
  });
});

describe('isSegmented / isTerminalStatus', () => {
  it('detects segments from asset entries', () => {
    expect(
      isSegmented({
        assets: [{ assetId: 'a', role: 'primary', subjects: [] }],
        hasSegments: false,
      } as never)
    ).toBe(false);
    expect(
      isSegmented({
        assets: [
          {
            assetId: 'a',
            role: 'primary',
            subjects: [
              {
                label: 'Intro',
                ref: {
                  kind: 'asset_segment',
                  assetId: 'a',
                  extent: { kind: 'time_point', time: { value: 0, rate: 1 } },
                },
              },
            ],
          },
        ],
        hasSegments: false,
      } as never)
    ).toBe(true);
  });

  it('honours the hasSegments projection flag', () => {
    expect(isSegmented({ assets: [], hasSegments: true } as never)).toBe(true);
  });

  it('marks terminal statuses', () => {
    expect(isTerminalStatus('approved')).toBe(true);
    expect(isTerminalStatus('partially_approved')).toBe(true);
    expect(isTerminalStatus('cancelled')).toBe(true);
    expect(isTerminalStatus('in_progress')).toBe(false);
    expect(isTerminalStatus('pending')).toBe(false);
  });
});
