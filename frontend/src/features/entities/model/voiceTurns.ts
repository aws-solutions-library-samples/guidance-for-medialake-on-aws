/**
 * Speaker turns of an hour asset — pure helpers, no React.
 *
 * A voice the registry recognises is heard in an hour asset as one or more "hour
 * speakers". The hour's `audio.speaker-turns` lane holds one row per turn, and each row
 * names the speaker assignment and the hour speaker that spoke it. These helpers pick a
 * voice's turns out of that lane, for every surface that points at where a voice is heard.
 */

import type { SegmentItem } from '@/features/asset-detail/api/segments';

/** The lane that holds an hour asset's speaker turns. */
export const SPEAKER_TURNS_NAMESPACE = 'audio.speaker-turns';

/** One hour speaker: the assignment that numbered the speakers, and the speaker's id in it. */
export interface HourSpeakerRef {
  assignmentId: string;
  hourSpeakerId: string;
}

/** The hour's turn rows spoken by one of these hour speakers, in the lane's own order. */
export function speakerTurns(
  rows: readonly SegmentItem[],
  speakers: readonly HourSpeakerRef[]
): SegmentItem[] {
  const wanted = new Set(speakers.map((s) => `${s.assignmentId}/${s.hourSpeakerId}`));
  return rows.filter((row) => {
    const assignment = row.payload?.speakerAssignmentId;
    const speaker = row.payload?.speaker;
    return (
      typeof assignment === 'string' &&
      typeof speaker === 'string' &&
      wanted.has(`${assignment}/${speaker}`)
    );
  });
}
