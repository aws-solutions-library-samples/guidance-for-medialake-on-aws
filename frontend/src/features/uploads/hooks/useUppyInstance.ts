/**
 * Uppy instance hook with AWS S3 plugin
 * Requirements: 1.2, 1.3
 *
 * Configures Uppy with:
 * - shouldUseMultipart based on file size threshold
 * - getUploadParameters for single-part uploads
 * - createMultipartUpload, signPart, completeMultipartUpload, abortMultipartUpload for multipart
 *
 * All control-plane calls go through the shared authenticated `api` client
 * (backend routes live under `/uploads/*` and responses ride the standard
 * `{ data, meta }` envelope). Only the actual byte transfer (PUT to the
 * presigned S3 URL) is performed by Uppy itself.
 */

import { useState, useEffect } from 'react';
import Uppy from '@uppy/core';
import AwsS3 from '@uppy/aws-s3';
import { api } from '@/shared/api';
import { logger } from '@/utils/logger';
import { presignPathFor } from '../api';
import { resolveFileType } from '../config/mime-types';
import { putHeaders } from '../config/put-headers';
import type { UploadConfig, UploadDestination } from '../config/types';

interface UseUppyInstanceOptions {
  config: UploadConfig;
  /**
   * Where the bytes go. Undefined target = the managed media library (asset
   * context). Connector targets may carry a destinationPrefix (folder inside
   * the connector's prefix jail); alias targets fix the destination server-side.
   * Held in a ref so changing the selection does NOT rebuild the Uppy instance.
   */
  destination?: UploadDestination;
  onComplete?: (result: unknown) => void;
  onError?: (error: Error) => void;
}

interface Envelope<T> {
  data: T;
}

/**
 * Single-part completions in flight, per Uppy instance.
 *
 * Uppy's AwsS3 plugin has a completion hook for MULTIPART only
 * (`completeMultipartUpload`); the single-part path ends at the S3 PUT. Media
 * Lake still needs `POST /uploads/complete` for every upload — that is where
 * the object is verified (head_object: declared-size + eTag), the provenance
 * tags are stamped, and the registration handoff happens. Without it a
 * sub-threshold upload lands in S3 and then silently stops: session stuck
 * `pending`, no asset, nothing in recently-ingested, no pipelines.
 *
 * A WeakMap (not a React ref) keeps this out of render entirely.
 */
const pendingCompletions = new WeakMap<Uppy, Promise<unknown>[]>();

/** Meta keys used to carry OUR session identifiers across the S3 PUT. */
interface MediaLakeFileMeta {
  medialakeUploadId?: string;
  medialakeS3Key?: string;
  medialakeSinglePart?: boolean;
}

interface PresignedUrlData {
  uploadId: string;
  s3Key: string;
  isMultipart: boolean;
  /** Single-part only. */
  url?: string;
  headers?: Record<string, string>;
  /** Multipart only. */
  s3UploadId?: string;
}

interface SignPartData {
  url: string;
  headers?: Record<string, string>;
}

/** Uppy meta shape carrying the selected destination (Uppy is the mutable store). */
interface UppyDestinationMeta {
  uploadDestination?: UploadDestination;
}

export function useUppyInstance({
  config,
  destination,
  onComplete,
  onError,
}: UseUppyInstanceOptions) {
  const [uppy] = useState(() => {
    const instance = new Uppy({
      id: `uppy-${config.context}`,
      restrictions: {
        maxNumberOfFiles: config.maxFiles,
        maxFileSize: config.maxFileSize,
        allowedFileTypes: config.allowedTypes,
      },
      autoProceed: false,
    });

    pendingCompletions.set(instance, []);

    // Single-part completion: fires after the S3 PUT succeeds. Multipart is
    // handled by completeMultipartUpload below, so this only acts on files the
    // single-part path tagged.
    instance.on('upload-success', (file) => {
      const meta = (file?.meta ?? {}) as MediaLakeFileMeta;
      if (!meta.medialakeSinglePart || !meta.medialakeUploadId || !meta.medialakeS3Key) return;
      const promise = api
        .post<Envelope<Record<string, unknown>>>('uploads/complete', {
          uploadId: meta.medialakeUploadId,
          s3Key: meta.medialakeS3Key,
          isMultipart: false,
        })
        .catch((error: unknown) => {
          // Surface rather than swallow: the bytes are in S3 but the upload is
          // not registered, which is exactly the failure mode that looks like
          // "my file vanished".
          logger.error('[useUppyInstance] single-part completion failed', { error });
          throw error;
        });
      pendingCompletions.get(instance)?.push(promise);
    });

    instance.use(AwsS3, {
      // Concurrent CONNECTIONS across the whole queue (multipart uses many
      // requests per file) — the parallelism dial for large batches.
      limit: config.limit,
      // Per-chunk retry backoff; also applies to signPart.
      retryDelays: config.retryDelays,
      // Automatic multipart for files > threshold
      shouldUseMultipart: (file) => (file.size ?? 0) > config.multipartThreshold,

      // Presigned URL for single-part uploads
      async getUploadParameters(file, options) {
        // Resolve from the extension when the browser left `type` empty (EXR, DPX,
        // camera RAW, ...). This is also the Content-Type S3 stores, which is what
        // asset classification later reads back via HeadObject.
        const fileType = resolveFileType({ name: file.name, type: file.type });
        const dest = (instance.getState().meta as UppyDestinationMeta).uploadDestination;
        const { data } = await api.post<Envelope<PresignedUrlData>>(
          presignPathFor(dest?.target),
          {
            fileName: file.name,
            fileType,
            fileSize: file.size,
            isMultipart: false,
            ...(dest?.target?.type === 'connector' && dest.destinationPrefix
              ? { destinationPrefix: dest.destinationPrefix }
              : {}),
          },
          { signal: options.signal }
        );

        // Carry OUR session ids across the PUT so upload-success can complete
        // the upload (Uppy's single-part path has no completion hook).
        instance.setFileMeta(file.id, {
          medialakeUploadId: data.uploadId,
          medialakeS3Key: data.s3Key,
          medialakeSinglePart: true,
        } satisfies MediaLakeFileMeta);

        return {
          method: 'PUT' as const,
          url: data.url ?? '',
          headers: putHeaders(fileType, data.headers),
        };
      },

      // Multipart: create upload
      async createMultipartUpload(file) {
        const dest = (instance.getState().meta as UppyDestinationMeta).uploadDestination;
        const { data } = await api.post<Envelope<PresignedUrlData>>(presignPathFor(dest?.target), {
          fileName: file.name,
          fileType: resolveFileType({ name: file.name, type: file.type }),
          fileSize: file.size,
          isMultipart: true,
          ...(dest?.target?.type === 'connector' && dest.destinationPrefix
            ? { destinationPrefix: dest.destinationPrefix }
            : {}),
        });

        return {
          uploadId: data.s3UploadId ?? '',
          key: data.s3Key,
        };
      },

      // Multipart: list parts (required by Uppy)
      async listParts(_file, { uploadId, key, signal }) {
        // For our use case, we don't need to resume uploads
        // Return empty array - Uppy will upload all parts fresh
        void uploadId;
        void key;
        void signal;
        return [];
      },

      // Multipart: sign each part
      async signPart(_file, partData) {
        const { data } = await api.post<Envelope<SignPartData>>(
          'uploads/sign-part',
          {
            uploadId: partData.uploadId,
            key: partData.key,
            partNumber: partData.partNumber,
          },
          { signal: partData.signal }
        );

        return { url: data.url, headers: data.headers };
      },

      // Multipart: complete upload
      async completeMultipartUpload(_file, { uploadId, key, parts }) {
        const { data } = await api.post<Envelope<Record<string, unknown>>>('uploads/complete', {
          uploadId,
          s3Key: key,
          isMultipart: true,
          parts: parts.map((p) => ({
            partNumber: p.PartNumber,
            eTag: p.ETag,
          })),
        });

        return data;
      },

      // Multipart: abort on cancel (cleanup handled by S3 lifecycle)
      async abortMultipartUpload(_file, { uploadId, key }) {
        // Fire-and-forget; S3 lifecycle rules handle orphaned uploads
        api.post('uploads/abort', { uploadId, s3Key: key }).catch(() => {
          // Ignore errors - S3 lifecycle will clean up
        });
      },
    });

    return instance;
  });

  // Keep the selected destination in Uppy's meta so the control-plane
  // callbacks (created once, at instance construction) always read the latest
  // value at upload time — without touching React refs during render.
  useEffect(() => {
    uppy.setMeta({ uploadDestination: destination } satisfies UppyDestinationMeta);
  }, [uppy, destination]);

  useEffect(() => {
    const handleComplete = (result: unknown) => {
      const pending = pendingCompletions.get(uppy) ?? [];
      if (pending.length === 0) {
        onComplete?.(result);
        return;
      }
      // Drain the queue before reporting completion: callers refresh asset
      // lists on this callback, and firing it early shows a stale library.
      const inFlight = pending.splice(0, pending.length);
      void Promise.allSettled(inFlight).then((settled) => {
        // A rejected completion means the object reached S3 but the session was
        // never completed server-side, so nothing registers it. Reporting
        // success here would tell the user the upload worked while the asset
        // silently never appears -- surface it instead.
        const failed = settled.filter((r): r is PromiseRejectedResult => r.status === 'rejected');
        if (failed.length > 0) {
          onError?.(
            failed[0].reason instanceof Error
              ? failed[0].reason
              : new Error(String(failed[0].reason))
          );
        }
        onComplete?.(result);
      });
    };

    const handleError = (error: Error) => {
      onError?.(error);
    };

    uppy.on('complete', handleComplete);
    uppy.on('error', handleError);

    return () => {
      uppy.off('complete', handleComplete);
      uppy.off('error', handleError);
    };
  }, [uppy, onComplete, onError]);

  useEffect(() => {
    return () => {
      uppy.destroy();
    };
  }, [uppy]);

  return uppy;
}
