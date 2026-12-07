/**
 * segmentAnchors tests — client-side anchor validation.
 */
import { describe, it, expect } from 'vitest';
import {
  applyDraftPatch,
  draftFromLaneRow,
  draftsToSubjects,
  newDraftSegment,
  segmentModeForAssetType,
  validateDraftSegment,
  type DraftSegment,
} from '../segmentAnchors';

describe('segmentModeForAssetType', () => {
  it('maps asset types to anchor families', () => {
    expect(segmentModeForAssetType('video')).toBe('time');
    expect(segmentModeForAssetType('audio')).toBe('time');
    expect(segmentModeForAssetType('document')).toBe('page');
    expect(segmentModeForAssetType('pdf')).toBe('page');
    expect(segmentModeForAssetType('image')).toBe('region');
    expect(segmentModeForAssetType('archive')).toBe('unsupported');
    expect(segmentModeForAssetType(null)).toBe('unsupported');
  });
});

describe('validateDraftSegment (time range)', () => {
  const base = (overrides: Partial<DraftSegment>): DraftSegment => ({
    ...newDraftSegment('time'),
    ...overrides,
  });

  it('requires both start and end', () => {
    expect(validateDraftSegment(base({ timeStartMs: '', timeEndMs: '' }))).toBe('TIME_REQUIRED');
  });

  it('rejects start >= end', () => {
    expect(validateDraftSegment(base({ timeStartMs: '500', timeEndMs: '500' }))).toBe('TIME_ORDER');
    expect(validateDraftSegment(base({ timeStartMs: '900', timeEndMs: '100' }))).toBe('TIME_ORDER');
  });

  it('rejects negative start', () => {
    expect(validateDraftSegment(base({ timeStartMs: '-1', timeEndMs: '100' }))).toBe(
      'TIME_NEGATIVE'
    );
  });

  it('accepts a valid range', () => {
    expect(validateDraftSegment(base({ timeStartMs: '0', timeEndMs: '100' }))).toBeNull();
  });
});

describe('validateDraftSegment (page range)', () => {
  const base = (overrides: Partial<DraftSegment>): DraftSegment => ({
    ...newDraftSegment('page'),
    ...overrides,
  });

  it('requires pages >= 1', () => {
    expect(validateDraftSegment(base({ pageStart: '0', pageEnd: '3' }))).toBe('PAGE_MIN');
  });

  it('rejects end < start', () => {
    expect(validateDraftSegment(base({ pageStart: '5', pageEnd: '2' }))).toBe('PAGE_ORDER');
  });

  it('accepts a valid page range', () => {
    expect(validateDraftSegment(base({ pageStart: '1', pageEnd: '3' }))).toBeNull();
  });
});

describe('validateDraftSegment (region note)', () => {
  it('requires a note (label)', () => {
    expect(validateDraftSegment({ ...newDraftSegment('region'), label: '' })).toBe(
      'REGION_NOTE_REQUIRED'
    );
    expect(
      validateDraftSegment({ ...newDraftSegment('region'), label: 'Top-left logo' })
    ).toBeNull();
  });
});

describe('draftsToSubjects', () => {
  it('converts a time draft to an asset-segment time range on the reviewed asset', () => {
    const [subject] = draftsToSubjects('a1', [
      { ...newDraftSegment('time'), label: ' Intro ', timeStartMs: '1000', timeEndMs: '2500' },
    ]);
    expect(subject).toEqual({
      ref: {
        kind: 'asset_segment',
        assetId: 'a1',
        extent: {
          kind: 'time_range',
          timeRange: {
            start_time: { value: 1000, rate: 1000 },
            duration: { value: 1500, rate: 1000 },
          },
        },
      },
      label: 'Intro',
    });
  });

  it('converts a page draft to a page range', () => {
    const [subject] = draftsToSubjects('doc', [
      { ...newDraftSegment('page'), pageStart: '2', pageEnd: '4' },
    ]);
    expect(subject!.ref.extent).toEqual({ kind: 'page_range', pageStart: 2, pageEnd: 4 });
  });

  it('converts a region note to a full-frame region', () => {
    const [subject] = draftsToSubjects('img', [{ ...newDraftSegment('region'), label: 'Logo' }]);
    expect(subject!.ref.extent).toEqual({
      kind: 'region',
      box: { x: 0, y: 0, width: 1, height: 1 },
    });
    expect(subject!.label).toBe('Logo');
  });

  it('a picked lane row carries its row as provenance and pins its lane version', () => {
    const draft = draftFromLaneRow({
      id: 'row-9',
      startMs: 80_040,
      endMs: 105_120,
      label: 'Speaker 2',
      namespace: 'audio.speaker-turns',
      version: 3,
    });
    expect(validateDraftSegment(draft)).toBeNull();
    const [subject] = draftsToSubjects('a1', [draft]);
    expect(subject!.provenance).toEqual([
      { namespace: 'audio.speaker-turns', version: 3, rowId: 'row-9' },
    ]);
    expect(subject!.metadata).toEqual({ include: 'all', versions: { 'audio.speaker-turns': 3 } });
    expect(subject!.label).toBe('Speaker 2');
  });

  it('collapses drafts on the same extent into one subject', () => {
    const a = { ...newDraftSegment('time'), timeStartMs: '0', timeEndMs: '10' };
    const b = { ...newDraftSegment('time'), label: 'again', timeStartMs: '0', timeEndMs: '10' };
    expect(draftsToSubjects('a1', [a, b])).toHaveLength(1);
  });
});

describe('applyDraftPatch', () => {
  const picked = () =>
    draftFromLaneRow({
      id: 'row-1',
      startMs: 1000,
      endMs: 2000,
      label: 'Shot 1',
      namespace: 'video.shots',
      version: 4,
    });

  it("keeps a picked draft's provenance on a label edit", () => {
    expect(applyDraftPatch(picked(), { label: 'Opening' }).provenance).toEqual({
      namespace: 'video.shots',
      version: 4,
      rowId: 'row-1',
    });
  });

  it('drops the provenance once the range is edited — it no longer names that row', () => {
    const edited = applyDraftPatch(picked(), { timeEndMs: '2500' });
    expect(edited.provenance).toBeUndefined();
    expect(draftsToSubjects('a1', [edited])[0]).not.toHaveProperty('metadata');
  });

  it('keeps it when the "edit" leaves the range unchanged', () => {
    expect(applyDraftPatch(picked(), { timeStartMs: '1000' }).provenance).toBeDefined();
  });
});
