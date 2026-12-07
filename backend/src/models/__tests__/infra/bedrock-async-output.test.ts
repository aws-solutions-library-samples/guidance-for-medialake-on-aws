/**
 * Tests for reading Bedrock's asynchronous invocation output.
 *
 * This reader is the seam between "the provider finished" and "we have vectors",
 * and its whole difficulty is that Bedrock's output layout is not one file. It
 * writes the model output alongside a `manifest.json` job-metadata sidecar, and
 * some models write one object per segment rather than a single `output.json`.
 *
 * The load-bearing assertion is the sidecar exclusion. `manifest.json` is valid
 * JSON (`{"requestId": "..."}`) with no embedding in it, and it sorts BEFORE
 * `output.json` — so reading it made the first genuinely successful Marengo
 * invocation fail as `EMBEDDING_SHAPE_UNRECOGNIZED` on the sidecar while the
 * real 512-dim vector sat unread in the next object. That failure named the
 * item, not the sidecar, which is exactly why it costs a live run to find.
 */

import { describe, it, expect, beforeEach, vi } from 'vitest';
import { mockClient } from 'aws-sdk-client-mock';
import { S3Client, ListObjectsV2Command, GetObjectCommand } from '@aws-sdk/client-s3';

const s3Mock = mockClient(S3Client);

const { readAsyncOutputDocuments, parseS3Uri } = await import(
    '../../infra/bedrock-async-invoke.js'
);

/** Stub a body that behaves like the SDK's streaming blob. */
const body = (value: unknown) => ({
    transformToString: async () => JSON.stringify(value),
});

const OUTPUT = { data: [{ embedding: [0.1, 0.2, 0.3] }] };
const MANIFEST = { requestId: 'd69157ca-1b49-4b0f-82fd-5e9dbdcd3a75' };

beforeEach(() => {
    s3Mock.reset();
    vi.clearAllMocks();
});

describe('parseS3Uri', () => {
    it('splits bucket from key', () => {
        expect(parseS3Uri('s3://b/tenants/t-1/embed/job/0/')).toEqual({
            bucket: 'b',
            key: 'tenants/t-1/embed/job/0/',
        });
    });

    it('treats a bare bucket URI as an empty key', () => {
        expect(parseS3Uri('s3://b')).toEqual({ bucket: 'b', key: '' });
    });
});

describe('readAsyncOutputDocuments', () => {
    it("skips Bedrock's manifest.json sidecar and returns only model output", async () => {
        s3Mock.on(ListObjectsV2Command).resolves({
            Contents: [
                { Key: 'tenants/t-1/embed/job/0/xyz/manifest.json' },
                { Key: 'tenants/t-1/embed/job/0/xyz/output.json' },
            ],
        });
        s3Mock
            .on(GetObjectCommand, { Key: 'tenants/t-1/embed/job/0/xyz/output.json' })
            .resolves({ Body: body(OUTPUT) as never });
        s3Mock
            .on(GetObjectCommand, { Key: 'tenants/t-1/embed/job/0/xyz/manifest.json' })
            .resolves({ Body: body(MANIFEST) as never });

        const documents = await readAsyncOutputDocuments('s3://b/tenants/t-1/embed/job/0/');

        expect(documents).toEqual([OUTPUT]);
    });

    it('reads every remaining JSON object, in key order', async () => {
        // Segment-per-object models: order is the clip order, so it must be the
        // sorted key order and not S3's listing order.
        s3Mock.on(ListObjectsV2Command).resolves({
            Contents: [
                { Key: 'p/segment-2.json' },
                { Key: 'p/manifest.json' },
                { Key: 'p/segment-1.json' },
            ],
        });
        s3Mock.on(GetObjectCommand, { Key: 'p/segment-1.json' }).resolves({
            Body: body({ embedding: [1] }) as never,
        });
        s3Mock.on(GetObjectCommand, { Key: 'p/segment-2.json' }).resolves({
            Body: body({ embedding: [2] }) as never,
        });

        const documents = await readAsyncOutputDocuments('s3://b/p/');

        expect(documents).toEqual([{ embedding: [1] }, { embedding: [2] }]);
    });

    it('ignores non-JSON keys', async () => {
        s3Mock.on(ListObjectsV2Command).resolves({
            Contents: [{ Key: 'p/output.json' }, { Key: 'p/_SUCCESS' }],
        });
        s3Mock.on(GetObjectCommand).resolves({ Body: body(OUTPUT) as never });

        expect(await readAsyncOutputDocuments('s3://b/p/')).toEqual([OUTPUT]);
    });

    it('fails loudly when the prefix holds only the sidecar', async () => {
        // A job that produced no model output is a real failure and must not
        // degrade into "zero documents, zero vectors, no error".
        s3Mock.on(ListObjectsV2Command).resolves({
            Contents: [{ Key: 'p/manifest.json' }],
        });

        await expect(readAsyncOutputDocuments('s3://b/p/')).rejects.toThrow(/No JSON output/);
    });

    it('appends a trailing slash so a prefix cannot match a sibling', async () => {
        s3Mock.on(ListObjectsV2Command).resolves({ Contents: [{ Key: 'p/output.json' }] });
        s3Mock.on(GetObjectCommand).resolves({ Body: body(OUTPUT) as never });

        await readAsyncOutputDocuments('s3://b/p');

        expect(s3Mock.commandCalls(ListObjectsV2Command)[0]!.args[0].input.Prefix).toBe('p/');
    });
});
