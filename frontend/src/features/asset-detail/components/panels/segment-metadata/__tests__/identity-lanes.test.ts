/**
 * The identity lanes' payload keys are data model, held in one module. This test keeps them
 * honest: every key is a field of the shipped block of its lane. The catalog JSON is read
 * only, from the service's source tree, as the one place the screens look at the service's
 * files.
 */
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { FACE_KEYS, SPEAKER_TURN_KEYS, readFace, readSpeakerTurn } from '../identity-lanes';
import type { SegmentItem } from '../../../../api/segments';

const CATALOG = '../backend/src/schema/domain/catalog';

interface CatalogField {
  field_id: string;
  name: string;
}
interface CatalogBlock {
  namespace: string;
  field_refs: Array<{ field_id: string }>;
}

function fieldNamesOf(namespace: string): string[] {
  const fields = (
    JSON.parse(readFileSync(`${CATALOG}/fields.json`, 'utf8')) as {
      fields: CatalogField[];
    }
  ).fields;
  const blocks = (
    JSON.parse(readFileSync(`${CATALOG}/blocks.json`, 'utf8')) as {
      blocks: CatalogBlock[];
    }
  ).blocks;
  const block = blocks.find((candidate) => candidate.namespace === namespace);
  expect(block, `${namespace} is a shipped block`).toBeDefined();
  const byId = new Map(fields.map((field) => [field.field_id, field.name]));
  return (block?.field_refs ?? []).map((ref) => byId.get(ref.field_id) ?? ref.field_id);
}

describe('the identity lanes’ keys', () => {
  it('are fields of the shipped audio.speaker-turns block', () => {
    const names = fieldNamesOf('audio.speaker-turns');
    for (const key of Object.values(SPEAKER_TURN_KEYS)) expect(names).toContain(key);
  });

  it('are fields of the shipped appearances.people block', () => {
    const names = fieldNamesOf('appearances.people');
    for (const key of Object.values(FACE_KEYS)) expect(names).toContain(key);
  });
});

describe('reading an identity row', () => {
  const row = (payload: Record<string, unknown>) => ({ payload }) as unknown as SegmentItem;

  it('reads a speaker turn through the keys, trimmed, with blanks as null', () => {
    expect(
      readSpeakerTurn(
        row({
          speaker: ' spk_1 ',
          speakerAssignmentId: 'a-1',
          nameSource: 'voice_match',
          speakerName: '   ',
          personId: 'p-1',
          globalSpeakerId: 'vs_4',
        })
      )
    ).toEqual({
      speaker: 'spk_1',
      assignment: 'a-1',
      nameSource: 'voice_match',
      speakerName: null,
      personId: 'p-1',
      globalSpeakerId: 'vs_4',
    });
  });

  it('reads an appearance through the keys', () => {
    expect(
      readFace(
        row({ faceAssignmentId: 'f-1', hourFaceId: 'F3', personId: 'p-2', globalFaceId: 'fc_9' })
      )
    ).toEqual({
      assignment: 'f-1',
      face: 'F3',
      nameSource: null,
      personId: 'p-2',
      globalFaceId: 'fc_9',
    });
  });
});
