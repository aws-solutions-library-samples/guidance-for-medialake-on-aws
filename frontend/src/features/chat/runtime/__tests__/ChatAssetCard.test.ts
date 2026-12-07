/**
 * Asset ids are read out of whatever a tool call carried, so every asset-touching
 * tool renders a card without the agent learning a second way to say "this asset".
 * The extraction is shape-agnostic on purpose — a per-tool matcher renders nothing
 * the day a payload shape changes — so what is pinned here is that it finds ids in
 * the real shapes, de-duplicates, and stays bounded.
 */
import { describe, expect, it } from 'vitest';

import {
  assetIdsIn,
  __toCardData as toCardData,
  generatedMediaIn,
  toGeneratedCardData,
} from '../ChatAssetCard';

describe('assetIdsIn', () => {
  it('finds the asset a model invocation was run on', () => {
    // invoke_model names it inside a nested media part ref.
    const args = {
      model: { providerId: 'bedrock', providerModelId: 'amazon.nova-lite-v1:0' },
      input: {
        messages: [
          {
            role: 'user',
            content: [
              { type: 'text', text: 'Describe this' },
              {
                type: 'media',
                mediaType: 'image',
                ref: { kind: 'asset', assetId: '01a05513927b_a25d0b45775d' },
              },
            ],
          },
        ],
      },
    };
    expect(assetIdsIn(args)).toEqual(['01a05513927b_a25d0b45775d']);
  });

  it('finds every asset a search returned, in order', () => {
    const result = {
      data: { items: [{ assetId: 'a-1' }, { assetId: 'a-2' }, { assetId: 'a-3' }] },
    };
    expect(assetIdsIn(result)).toEqual(['a-1', 'a-2', 'a-3']);
  });

  it('reads a JSON string payload, because some parts arrive as text', () => {
    expect(assetIdsIn(JSON.stringify({ assetId: 'a-9' }))).toEqual(['a-9']);
  });

  it('de-duplicates across args and result', () => {
    // The same asset normally appears in both the request and the response;
    // rendering it twice would read as two different assets.
    expect(assetIdsIn({ assetId: 'a-1' }, { data: { assetId: 'a-1' } })).toEqual(['a-1']);
  });

  it('caps the count so a transcript does not become a grid', () => {
    const many = { items: Array.from({ length: 40 }, (_, i) => ({ assetId: `a-${i}` })) };
    expect(assetIdsIn(many)).toHaveLength(12);
  });

  it('is safe on empty, malformed and non-JSON input', () => {
    expect(assetIdsIn(undefined)).toEqual([]);
    expect(assetIdsIn(null)).toEqual([]);
    expect(assetIdsIn('not json at all')).toEqual([]);
    expect(assetIdsIn({})).toEqual([]);
    // An empty-string id would render a card that can never load.
    expect(assetIdsIn({ assetId: '' })).toEqual([]);
  });

  it('does not mistake a similarly named key for an asset id', () => {
    expect(assetIdsIn({ assetIds: ['a-1'], relatedAssetId: 'a-2' })).toEqual([]);
  });

  it('terminates on deeply nested and self-referential input', () => {
    const deep: Record<string, unknown> = { assetId: 'top' };
    let node = deep;
    for (let i = 0; i < 50; i += 1) {
      const child: Record<string, unknown> = {};
      node.child = child;
      node = child;
    }
    node.assetId = 'too-deep';
    const found = assetIdsIn(deep);
    expect(found).toContain('top');
    // Depth-bounded, so the buried one is not reached — and it returns rather
    // than recursing without limit.
    expect(found).not.toContain('too-deep');
  });
});

describe('toCardData', () => {
  it('reads the TRANSFORMED field names, not the raw API ones', () => {
    // useAsset runs transformApiAsset: title -> name, thumbnailPath ->
    // thumbnailUrl, assetType -> type. Reading the raw names produced a card
    // that rendered a generic file placeholder labelled with the asset id.
    const card = toCardData('a-1', {
      name: 'image-beach-sunset.jpg',
      type: 'image',
      thumbnailUrl: '/media/thumb/tenant/default/assets/a-1/x.webp',
      createdAt: '2026-08-30T23:49:01Z',
      updatedAt: '2026-08-30T23:49:16Z',
    });
    expect(card.filename).toBe('image-beach-sunset.jpg');
    expect(card.type).toBe('image');
    expect(card.thumbnail).toBe('/media/thumb/tenant/default/assets/a-1/x.webp');
    expect(card.fileType).toBe('Image');
  });

  it('falls back to the id rather than an empty label', () => {
    const card = toCardData('a-2', {});
    expect(card.filename).toBe('a-2');
    expect(card.type).toBe('unknown');
    expect(card.thumbnail).toBeUndefined();
  });
});

describe('generatedMediaIn', () => {
  /** A get_model_job result for a completed image generation. */
  const jobResult = {
    data: {
      status: 'succeeded',
      mediaOutputs: [
        {
          index: 0,
          s3Bucket: 'models-async-output',
          s3Key: 'tenants/t/sessions/s/turns/u/media/image-0.png',
          contentType: 'image/png',
          sizeBytes: 1510360,
          url: 'https://example.invalid/signed-0',
        },
      ],
    },
  };

  it('finds a stored media output in a job result', () => {
    expect(generatedMediaIn(jobResult)).toEqual([
      {
        url: 'https://example.invalid/signed-0',
        key: 'tenants/t/sessions/s/turns/u/media/image-0.png',
        contentType: 'image/png',
        sizeBytes: 1510360,
      },
    ]);
  });

  it('reads a result delivered as JSON text', () => {
    expect(generatedMediaIn(JSON.stringify(jobResult))).toHaveLength(1);
  });

  it('ignores a url with no stored object behind it', () => {
    // statusUrl, thumbnails and provider links all look like urls; only a
    // stored artifact carries an s3Key.
    expect(
      generatedMediaIn({ statusUrl: 'https://example.invalid/jobs/1', url: 'https://x/y' })
    ).toEqual([]);
  });

  it('de-duplicates by stored object, not by url', () => {
    // The same job read twice mints a different signature each time.
    const second = {
      data: {
        mediaOutputs: [
          { ...jobResult.data.mediaOutputs[0], url: 'https://example.invalid/signed-again' },
        ],
      },
    };
    expect(generatedMediaIn(jobResult, second)).toHaveLength(1);
  });

  it('finds nothing in a tool call that generated nothing', () => {
    expect(generatedMediaIn({ assetId: 'a-1' }, 'not json', null, undefined)).toEqual([]);
  });
});

describe('toGeneratedCardData', () => {
  it('labels an image as generated output rather than inventing a filename', () => {
    const card = toGeneratedCardData({ url: 'https://x/y', contentType: 'image/png' }, 0);
    expect(card.filename).toBe('Generated image');
    expect(card.type).toBe('image');
    // The card shows the artifact itself; there is no other thumbnail for it.
    expect(card.thumbnail).toBe('https://x/y');
  });

  it('carries the media type through so a clip is not labelled an image', () => {
    expect(toGeneratedCardData({ url: 'https://x/y', contentType: 'video/mp4' }, 0).type).toBe(
      'video'
    );
    expect(toGeneratedCardData({ url: 'https://x/y', contentType: 'audio/mp3' }, 0).type).toBe(
      'audio'
    );
  });

  it('defaults to image when the provider named no content type', () => {
    expect(toGeneratedCardData({ url: 'https://x/y' }, 0).type).toBe('image');
  });
});

describe('toGeneratedCardData media placement', () => {
  // The card's audio and video renderers mount an Omakase player from
  // mediaUrl and skip proxy resolution when it is set, which is what a
  // generated artifact needs: it has no asset id to resolve against.
  it('puts a clip in mediaUrl so the card plays it', () => {
    for (const contentType of ['audio/mpeg', 'video/mp4']) {
      const card = toGeneratedCardData({ url: 'https://x/clip', contentType }, 0);
      expect(card.mediaUrl).toBe('https://x/clip');
      // Not thumbnail: that would hand an mp4 to an <img>.
      expect(card.thumbnail).toBeUndefined();
    }
  });

  it('puts an image in thumbnail, which needs no player', () => {
    const card = toGeneratedCardData({ url: 'https://x/pic', contentType: 'image/png' }, 0);
    expect(card.thumbnail).toBe('https://x/pic');
    expect(card.mediaUrl).toBeUndefined();
  });
});

describe('generated card identity', () => {
  // The id becomes the DOM id of the Omakase container, so two clips in one
  // transcript must not share it.
  it('identifies a card by artifact, not by position', () => {
    const a = toGeneratedCardData(
      { url: 'https://x/1', contentType: 'audio/mpeg', key: 'tenants/t/jobs/j1/media/audio-0.mp3' },
      0
    );
    const b = toGeneratedCardData(
      { url: 'https://x/2', contentType: 'audio/mpeg', key: 'tenants/t/jobs/j2/media/audio-0.mp3' },
      0
    );
    expect(a.id).not.toBe(b.id);
  });

  it('falls back to the index when no key was recorded', () => {
    expect(toGeneratedCardData({ url: 'https://x/1' }, 3).id).toBe('generated-3');
  });

  it('carries the artifact key out of a job result', () => {
    const [media] = generatedMediaIn({
      data: {
        mediaOutputs: [
          {
            s3Key: 'tenants/t/jobs/j/media/audio-0.mp3',
            url: 'https://x/s',
            contentType: 'audio/mpeg',
          },
        ],
      },
    });
    expect(media.key).toBe('tenants/t/jobs/j/media/audio-0.mp3');
  });
});

describe('generated card id is selector-safe', () => {
  it('contains no characters that would break a CSS selector', () => {
    const card = toGeneratedCardData(
      {
        url: 'https://x/1',
        contentType: 'audio/mpeg',
        key: 'tenants/t/jobs/j1/media/audio-0.mp3',
      },
      0
    );
    // The id becomes a DOM id the player looks its container up by.
    expect(card.id).toMatch(/^[a-zA-Z0-9-]+$/);
    expect(() => document.querySelector(`#${card.id}`)).not.toThrow();
  });

  it('stays unique after the substitution', () => {
    const a = toGeneratedCardData(
      { url: 'https://x/1', key: 'tenants/t/jobs/j1/media/audio-0.mp3' },
      0
    );
    const b = toGeneratedCardData(
      { url: 'https://x/2', key: 'tenants/t/jobs/j2/media/audio-0.mp3' },
      0
    );
    expect(a.id).not.toBe(b.id);
  });
});

describe('generatedMediaIn — the handle a save needs', () => {
  it('carries the job id from the enclosing record', () => {
    // The route is POST models/jobs/{jobId}/save. The artifact itself carries no
    // handle the route accepts, so it has to come from the job around it.
    const result = {
      data: {
        jobId: 'job-abc',
        status: 'succeeded',
        mediaOutputs: [{ url: 'https://x/1.png', s3Key: 'out/1.png', contentType: 'image/png' }],
      },
    };
    expect(generatedMediaIn(result)[0]?.jobId).toBe('job-abc');
  });

  it('does not try to read the source asset', () => {
    // It arrives in the tool's `args` while the artifact arrives in its
    // `result` — sibling payloads, not ancestors — so no amount of descending
    // finds it. The card takes it as a prop, where both are in scope. Pinned
    // here so a future attempt to infer it from a sibling branch fails loudly
    // rather than silently attributing the wrong original.
    const payload = {
      args: { ref: { assetId: 'asset-source' } },
      data: {
        jobId: 'job-abc',
        mediaOutputs: [{ url: 'https://x/1.png', s3Key: 'out/1.png' }],
      },
    };
    expect(generatedMediaIn(payload)[0]).not.toHaveProperty('sourceAssetId');
  });

  it('attributes each artifact to its own job', () => {
    // The nearest enclosing job wins. Taking the first one seen would attribute
    // every artifact in a multi-job payload to whichever appeared first.
    const payload = {
      jobs: [
        { jobId: 'job-1', mediaOutputs: [{ url: 'https://x/1.png', s3Key: 'a/1.png' }] },
        { jobId: 'job-2', mediaOutputs: [{ url: 'https://x/2.png', s3Key: 'b/2.png' }] },
      ],
    };
    expect(generatedMediaIn(payload).map((m) => m.jobId)).toEqual(['job-1', 'job-2']);
  });

  it('omits the job id when nothing named one', () => {
    // Absent, not empty: the card hides the save row on absence, and an empty
    // string would address the route at /models/jobs//save.
    const result = { mediaOutputs: [{ url: 'https://x/1.png', s3Key: 'out/1.png' }] };
    expect(generatedMediaIn(result)[0]?.jobId).toBeUndefined();
  });

  it('still reads the artifact itself unchanged', () => {
    const result = {
      jobId: 'job-abc',
      mediaOutputs: [
        { url: 'https://x/1.png', s3Key: 'out/1.png', contentType: 'image/png', sizeBytes: 12 },
      ],
    };
    expect(generatedMediaIn(result)[0]).toMatchObject({
      url: 'https://x/1.png',
      key: 'out/1.png',
      contentType: 'image/png',
      sizeBytes: 12,
    });
  });
});

describe('assetIdsIn and pipeline references', () => {
  it('ignores an assetId that is a run-time reference', () => {
    const edits = {
      edits: [
        {
          op: 'update_node',
          node: 'n1',
          settings: { assetId: '{{nodes.manual_trigger.output.assetId}}' },
        },
        { op: 'update_node', node: 'n2', settings: { assetId: '${asset}' } },
      ],
    };
    expect(assetIdsIn(edits)).toEqual([]);
    expect(assetIdsIn({ assetId: 'a-123' })).toEqual(['a-123']);
  });
});
