/**
 * Tests for the speaker-turn helpers: a voice's turns are the rows that name both its
 * speaker assignment and its hour speaker.
 */

import { describe, expect, it } from 'vitest';
import type { SegmentItem } from '@/features/asset-detail/api/segments';
import { SPEAKER_TURNS_NAMESPACE, speakerTurns } from '../voiceTurns';

function turn(id: string, startMs: number, payload: Record<string, unknown>): SegmentItem {
  return { id, startMs, endMs: startMs + 1000, payload } as SegmentItem;
}

const rows = [
  turn('t1', 0, { speakerAssignmentId: 'asg-1', speaker: 'spk_0' }),
  turn('t2', 5000, { speakerAssignmentId: 'asg-1', speaker: 'spk_1' }),
  turn('t3', 9000, { speakerAssignmentId: 'asg-2', speaker: 'spk_1' }),
  turn('t4', 12000, { speakerAssignmentId: 'asg-1', speaker: 'spk_1' }),
  turn('t5', 15000, { speaker: 'spk_1' }),
  turn('t6', 18000, {}),
];

describe('speakerTurns', () => {
  it('names the lane the turns live in', () => {
    expect(SPEAKER_TURNS_NAMESPACE).toBe('audio.speaker-turns');
  });

  it('keeps the rows of one hour speaker under one assignment, in lane order', () => {
    const turns = speakerTurns(rows, [{ assignmentId: 'asg-1', hourSpeakerId: 'spk_1' }]);
    expect(turns.map((row) => row.id)).toEqual(['t2', 't4']);
  });

  it('does not match the same speaker id under another assignment', () => {
    const turns = speakerTurns(rows, [{ assignmentId: 'asg-2', hourSpeakerId: 'spk_1' }]);
    expect(turns.map((row) => row.id)).toEqual(['t3']);
  });

  it('takes several hour speakers at once', () => {
    const turns = speakerTurns(rows, [
      { assignmentId: 'asg-1', hourSpeakerId: 'spk_0' },
      { assignmentId: 'asg-2', hourSpeakerId: 'spk_1' },
    ]);
    expect(turns.map((row) => row.id)).toEqual(['t1', 't3']);
  });

  it('ignores rows that name no assignment or no speaker, and an empty ask', () => {
    expect(speakerTurns(rows, [{ assignmentId: '', hourSpeakerId: 'spk_1' }])).toEqual([]);
    expect(speakerTurns(rows, [])).toEqual([]);
  });
});
