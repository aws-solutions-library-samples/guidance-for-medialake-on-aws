/**
 * Pure logic of the identity queue.
 */

import { describe, expect, it } from 'vitest';
import type { IdentityProposalPayload } from '../types/review';
import {
  clusterNumber,
  proposalDecisionBlocker,
  proposalKindLabelKey,
  pruneProposalDecision,
  verbForProposalDecision,
} from './identity-logic';

const tagConflict: IdentityProposalPayload = {
  proposalId: 'vp_9',
  proposalKind: 'voice.voice_tag_conflict',
  subjects: [
    { role: 'a', entityId: 'e-1' },
    { role: 'b', entityId: 'e-2' },
  ],
  evidence: [],
  allowedDecisions: ['choose', 'keep_distinct', 'dismiss'],
};

describe('identity proposal logic', () => {
  it('maps kinds to their label keys', () => {
    expect(proposalKindLabelKey('voice.same_voice')).toBe('IDENTITY_QUEUE.KIND.VOICE_SAME_VOICE');
    expect(proposalKindLabelKey('voice.voice_tag_conflict')).toBe(
      'IDENTITY_QUEUE.KIND.VOICE_TAG_CONFLICT'
    );
    expect(proposalKindLabelKey('name.variant')).toBe('IDENTITY_QUEUE.KIND.NAME_VARIANT');
  });

  it('sends refusals and dismissals as rejections', () => {
    expect(verbForProposalDecision('merge')).toBe('approve');
    expect(verbForProposalDecision('keep_distinct')).toBe('reject');
    expect(verbForProposalDecision('dismiss')).toBe('reject');
  });

  it('blocks a decision the item does not offer, and a choice outside the listed persons', () => {
    expect(proposalDecisionBlocker(tagConflict, { decision: 'merge' })).toBe(
      'IDENTITY_QUEUE.ERROR_NOT_ALLOWED'
    );
    expect(
      proposalDecisionBlocker(tagConflict, { decision: 'choose', chosenEntityId: 'e-9' })
    ).toBe('IDENTITY_QUEUE.ERROR_CHOICE');
    expect(
      proposalDecisionBlocker(tagConflict, { decision: 'choose', chosenEntityId: 'e-2' })
    ).toBe(null);
  });

  it('prunes fields that belong to another decision', () => {
    expect(
      pruneProposalDecision({ decision: 'dismiss', survivorId: 'e-1', chosenEntityId: 'e-2' })
    ).toEqual({ decision: 'dismiss' });
  });

  it('reads cluster numbers', () => {
    expect(clusterNumber('vs_12')).toBe('12');
    expect(clusterNumber('fc_3')).toBe('3');
    expect(clusterNumber('e-1')).toBe(null);
  });
});
