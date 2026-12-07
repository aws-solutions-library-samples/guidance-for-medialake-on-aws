import { beforeEach, describe, expect, it, vi } from 'vitest';

const apiGet = vi.fn();
const apiPost = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => apiGet(...args),
      post: (...args: unknown[]) => apiPost(...args),
    },
  };
});

import { ApiError } from '@/shared/api/errors';
import {
  asStaleBase,
  saveMarkerEdit,
  segmentFieldErrors,
  StaleBaseError,
  type SaveMarkerEditInput,
} from '../segment-write';

const INPUT: SaveMarkerEditInput = {
  namespace: 'audio.transcript',
  segmentId: 'line-1',
  startMs: 61_000,
  baseDigest: 'd1a2b3c4d5e6f708',
  changes: { label: 'Dawn.', notes: null },
  destination: 'auto',
  base: { alias: 'production', version: 4 },
};

/** What goes on the wire: the row, its digest and the delta — never the bar. */
const WIRE = {
  namespace: 'audio.transcript',
  segmentId: 'line-1',
  startMs: 61_000,
  baseDigest: 'd1a2b3c4d5e6f708',
  changes: { label: 'Dawn.', notes: null },
  destination: 'auto',
};

function written(alias = 'production') {
  return {
    data: {
      namespace: 'audio.transcript',
      version: 6,
      alias,
      segmentCount: 450,
      gateReason: alias === 'production' ? 'write_mode_direct' : 'gate_hold',
    },
  };
}

function apiError(status: number, code: string, details: Record<string, unknown>) {
  return new ApiError({
    status,
    error: {
      code,
      message: code,
      correlationId: 'correlation-1',
      timestamp: '2026-01-01T00:00:00Z',
      details,
    },
  });
}

beforeEach(() => {
  apiGet.mockReset();
  apiPost.mockReset();
});

describe('saveMarkerEdit', () => {
  it('posts one field delta to the dedicated command without reading or rewriting the lane', async () => {
    apiPost.mockResolvedValue(written());

    await saveMarkerEdit('asset/1', INPUT);

    expect(apiGet).not.toHaveBeenCalled();
    expect(apiPost).toHaveBeenCalledOnce();
    expect(apiPost).toHaveBeenCalledWith('assets/asset%2F1/segments/edit', WIRE);
  });

  it('uses the reasoned descriptor endpoint only when it is the segment edit command', async () => {
    apiPost.mockResolvedValue(written());

    await saveMarkerEdit('ast-1', INPUT, '/assets/{assetId}/segments/edit');

    expect(apiPost).toHaveBeenCalledWith('assets/ast-1/segments/edit', WIRE);
  });

  it('falls back to the approved endpoint when a compatibility endpoint names bulk writes', async () => {
    apiPost.mockResolvedValue(written());

    await saveMarkerEdit('ast-1', INPUT, 'assets/ast-1/segments');

    expect(apiPost).toHaveBeenCalledWith('assets/ast-1/segments/edit', WIRE);
  });

  it('reports the server-returned alias and hold reason', async () => {
    apiPost.mockResolvedValue(written('candidate'));

    await expect(saveMarkerEdit('ast-1', INPUT)).resolves.toMatchObject({
      alias: 'candidate',
      published: false,
      gateReason: 'gate_hold',
      version: 6,
      segmentCount: 450,
    });
  });
});

describe('conflict and validation parsing', () => {
  it("reads the lane model's row conflict (the row changed since it was read)", () => {
    const result = asStaleBase(
      apiError(409, 'SEGMENT_CHUNK_CONFLICT', {
        namespace: 'audio.transcript',
        ranges: [{ fromMs: 61_000, toMs: 61_001 }],
      }),
      4
    );

    expect(result).toMatchObject({
      code: 'SEGMENT_CHUNK_CONFLICT',
      namespace: 'audio.transcript',
      baseAlias: 'production',
      baseVersion: 4,
      currentVersion: null,
    });
  });

  it('recovers a moved base and preserves the comparison path', () => {
    const result = asStaleBase(
      apiError(409, 'SEGMENT_STALE_BASE', {
        namespace: 'audio.transcript',
        baseAlias: 'production',
        baseVersion: 4,
        currentVersion: 6,
        diff: 'assets/ast-1/segments/diff?from=4&to=6',
      })
    );

    expect(result).toMatchObject({
      namespace: 'audio.transcript',
      baseAlias: 'production',
      baseVersion: 4,
      currentVersion: 6,
      diff: 'assets/ast-1/segments/diff?from=4&to=6',
    });
  });

  it('recovers a moved candidate using the candidate precondition fields', () => {
    const result = asStaleBase(
      apiError(409, 'SEGMENT_CANDIDATE_MOVED', {
        namespace: 'audio.transcript',
        expectedCandidateVersion: 5,
        currentCandidateVersion: 7,
      })
    );

    expect(result).toMatchObject({
      code: 'SEGMENT_CANDIDATE_MOVED',
      baseAlias: 'candidate',
      baseVersion: 5,
      currentVersion: 7,
    });
  });

  it('preserves an explicit null candidate precondition in conflicts', () => {
    const result = asStaleBase(
      apiError(409, 'SEGMENT_STALE_CANDIDATE', {
        namespace: 'audio.transcript',
        expectedCandidateVersion: null,
        currentCandidateVersion: 7,
      }),
      4
    );

    expect(result).toMatchObject({
      code: 'SEGMENT_STALE_CANDIDATE',
      baseAlias: 'candidate',
      baseVersion: null,
      currentVersion: 7,
    });
  });

  it('uses the caller base as an honest fallback and ignores unrelated conflicts', () => {
    expect(
      asStaleBase(
        apiError(409, 'SEGMENT_STALE_BASE', { namespace: 'audio.transcript', currentVersion: 6 }),
        4
      )
    ).toMatchObject({ baseVersion: 4 });
    expect(asStaleBase(apiError(409, 'SEGMENT_VERSION_CONFLICT', {}))).toBeNull();
  });

  it('passes through a local conflict', () => {
    const conflict = new StaleBaseError({
      namespace: 'x',
      baseAlias: 'candidate',
      baseVersion: 2,
      currentVersion: 3,
    });
    expect(asStaleBase(conflict)).toBe(conflict);
  });

  it('maps non-editable detail fields to inline leaf keys', () => {
    expect(
      segmentFieldErrors({
        status: 422,
        code: 'SEGMENT_FIELD_NOT_EDITABLE',
        message: 'one or more changed fields are not schema-editable; nothing was written',
        details: { namespace: 'audio.transcript', fields: ['audio.transcript.notes'] },
        validationErrors: [
          {
            field: 'audio.transcript.notes',
            message: 'field is not editable in the active schema',
          },
        ],
      })
    ).toEqual({ notes: 'field is not editable in the active schema' });
    expect(
      segmentFieldErrors({
        status: 422,
        code: 'SEGMENT_FIELD_NOT_EDITABLE',
        message: 'Fields are not editable',
        details: { fields: ['label', 'notes'] },
      })
    ).toEqual({ label: 'Fields are not editable', notes: 'Fields are not editable' });
  });

  it('recovers typed 422 field messages', () => {
    expect(
      segmentFieldErrors(
        apiError(422, 'SEGMENT_EDIT_INVALID', {
          fieldErrors: { label: 'Must not be blank', score: 'Must be at most 1' },
        })
      )
    ).toEqual({ label: 'Must not be blank', score: 'Must be at most 1' });
  });
});
