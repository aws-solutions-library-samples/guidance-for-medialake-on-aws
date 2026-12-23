/**
 * The payload keys of the two identity lanes: `audio.speaker-turns` and `appearances.people`.
 *
 * These keys are data model, not display config. They are the contract of the two platform
 * lanes with their pipelines and with the voice and face registries: `speakerAssignmentId` and
 * `speaker` form the registry key `{assignment}/{speaker}`. A job per key would be ten jobs
 * that two platform lanes use and a tenant cannot meaningfully reassign, and a block that moved
 * one would break name resolution without a sign. They live here, in one module, and a test
 * checks that each is a field of the matching shipped block.
 *
 * Whether these fields repeat in a row's details is the block's call: the shipped blocks set
 * them `hidden`.
 */

import type { SegmentItem } from '../../../api/segments';

/** Fields of the `audio.speaker-turns` block the speaker chip resolves a name from. */
export const SPEAKER_TURN_KEYS = {
  speaker: 'speaker',
  speakerName: 'speakerName',
  nameSource: 'nameSource',
  personId: 'personId',
  globalSpeakerId: 'globalSpeakerId',
  speakerAssignmentId: 'speakerAssignmentId',
} as const;

/** Fields of the `appearances.people` block the face chip resolves a name from. */
export const FACE_KEYS = {
  nameSource: 'nameSource',
  personId: 'personId',
  globalFaceId: 'globalFaceId',
  hourFaceId: 'hourFaceId',
  faceAssignmentId: 'faceAssignmentId',
} as const;

/** A payload value as trimmed text, or null when it is absent, not text or blank. */
export function payloadString(item: SegmentItem, key: string): string | null {
  const value = item.payload[key];
  return typeof value === 'string' && value.trim() ? value.trim() : null;
}

/** What a speaker-turn row says about who is speaking. */
export interface SpeakerTurnPayload {
  speaker: string | null;
  assignment: string | null;
  nameSource: string | null;
  speakerName: string | null;
  personId: string | null;
  globalSpeakerId: string | null;
}

export function readSpeakerTurn(row: SegmentItem): SpeakerTurnPayload {
  return {
    speaker: payloadString(row, SPEAKER_TURN_KEYS.speaker),
    assignment: payloadString(row, SPEAKER_TURN_KEYS.speakerAssignmentId),
    nameSource: payloadString(row, SPEAKER_TURN_KEYS.nameSource),
    speakerName: payloadString(row, SPEAKER_TURN_KEYS.speakerName),
    personId: payloadString(row, SPEAKER_TURN_KEYS.personId),
    globalSpeakerId: payloadString(row, SPEAKER_TURN_KEYS.globalSpeakerId),
  };
}

/** The raw `speaker` value of a row: text, or a number when a producer wrote one. */
export function rawSpeaker(row: SegmentItem): unknown {
  return row.payload[SPEAKER_TURN_KEYS.speaker];
}

/** What an appearance row says about which face it is. */
export interface FacePayload {
  assignment: string | null;
  face: string | null;
  nameSource: string | null;
  personId: string | null;
  globalFaceId: string | null;
}

export function readFace(row: SegmentItem): FacePayload {
  return {
    assignment: payloadString(row, FACE_KEYS.faceAssignmentId),
    face: payloadString(row, FACE_KEYS.hourFaceId),
    nameSource: payloadString(row, FACE_KEYS.nameSource),
    personId: payloadString(row, FACE_KEYS.personId),
    globalFaceId: payloadString(row, FACE_KEYS.globalFaceId),
  };
}
