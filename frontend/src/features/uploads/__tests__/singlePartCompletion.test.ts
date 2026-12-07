/**
 * Regression: the single-part upload path MUST call POST /uploads/complete.
 *
 *
 * Found live in a test deployment: Uppy's AwsS3 plugin exposes a completion hook for
 * multipart only, so every file under the 100 MiB threshold — the common case —
 * uploaded to S3 and then stopped. The session stayed `pending`, no provenance
 * tags were stamped, the registration handoff never ran, and the asset never
 * appeared (no recently-ingested entry, no pipelines). This pins the wiring:
 * the presign response's identifiers are carried on the file, and the
 * upload-success hook completes the upload.
 */

import { describe, expect, it, vi, beforeEach } from 'vitest';
import { renderHook } from '@testing-library/react';

const posted: Array<{ url: string; body: unknown }> = [];

vi.mock('@/shared/api', () => ({
  api: {
    post: vi.fn(async (url: string, body: unknown) => {
      posted.push({ url, body });
      if (url === 'uploads/presigned-url') {
        return {
          data: {
            uploadId: 'up-single-1',
            s3Key: 'assets/u-1/abcd1234/clip.png',
            isMultipart: false,
            url: 'https://s3.example/put',
            headers: {},
          },
        };
      }
      return { data: {} };
    }),
    get: vi.fn(async () => ({ data: { targets: [] } })),
    delete: vi.fn(async () => ({ data: {} })),
  },
}));

describe('single-part upload completion wiring', () => {
  beforeEach(() => {
    posted.length = 0;
  });

  it('carries the session ids on the file and completes after the PUT', async () => {
    const { useUppyInstance } = await import('../hooks/useUppyInstance');
    const { ASSET_UPLOAD_CONFIG } = await import('../config/upload-configs');

    const { result } = renderHook(() => useUppyInstance({ config: ASSET_UPLOAD_CONFIG }));
    const uppy = result.current as unknown as {
      emit: (event: string, ...args: unknown[]) => void;
    };

    // Simulate the state the single-part presign leaves behind (session ids
    // recorded on the file) followed by a successful S3 PUT. Before the fix
    // nothing listened for this and the upload was never completed.
    const meta = {
      medialakeUploadId: 'up-single-1',
      medialakeS3Key: 'assets/u-1/abcd1234/clip.png',
      medialakeSinglePart: true,
    };
    uppy.emit('upload-success', { id: 'f1', name: 'clip.png', meta });
    await new Promise((r) => setTimeout(r, 0));

    const complete = posted.find((p) => p.url === 'uploads/complete');
    expect(complete, 'single-part upload must POST /uploads/complete').toBeTruthy();
    expect(complete!.body).toMatchObject({
      uploadId: 'up-single-1',
      s3Key: 'assets/u-1/abcd1234/clip.png',
      isMultipart: false,
    });

    // A multipart file (no single-part marker) must NOT be completed here —
    // completeMultipartUpload owns that path.
    posted.length = 0;
    uppy.emit('upload-success', { id: 'f2', name: 'big.mp4', meta: {} });
    await new Promise((r) => setTimeout(r, 0));
    expect(posted.find((p) => p.url === 'uploads/complete')).toBeFalsy();
  });
});
