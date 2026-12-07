/**
 * Keeping a generated artifact.
 *
 * The artifact expires with its working bucket, so this row is the only thing that
 * makes it permanent. What is pinned here is the behaviour that is easy to get
 * wrong and invisible when it is:
 *
 * - the asset id is NOT available when the save returns, because the connector
 *   registers the object afterwards — so the row polls, and a 404 while it waits is
 *   the expected answer rather than a failure;
 * - the derivative action is offered only when exactly one source asset is known,
 *   since `derivative_of` without a source is not a well-formed instruction.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

// Interpolates like the real `t`, because one label is built from values and a
// stub that returned the raw '{{label}}' would pass a test the UI would fail.
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      const template = (opts?.defaultValue as string) ?? key;
      return template.replace(/\{\{(\w+)\}\}/g, (_m, name) => String(opts?.[name] ?? ''));
    },
  }),
}));

const post = vi.fn();
const get = vi.fn();
vi.mock('@/shared/api', () => ({
  api: {
    post: (...args: unknown[]) => post(...args),
    get: (...args: unknown[]) => get(...args),
  },
}));

const { GeneratedMediaSaveRow } = await import('../GeneratedMediaSaveRow');

const MEDIA = {
  url: 'https://example/1.png',
  key: 'out/1.png',
  contentType: 'image/png',
  jobId: 'job-abc',
};

const SAVED = {
  data: {
    saved: [
      {
        bucket: 'ex-dev-uploads',
        key: 'shared/default/generated/job-abc/0-image-0.png',
        rootId: 'c5ca63a5-02d6-5db7-8cc7-23d8a425fbca',
      },
    ],
    registration: 'pending',
  },
};

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  vi.useRealTimers();
});

describe('what the row offers', () => {
  it('offers a save', () => {
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    expect(screen.getByRole('button', { name: /save to library/i })).toBeInTheDocument();
  });

  it('the default save LINKS when a source is known', async () => {
    // The bug this fixes: new_asset refuses a source by design, so making it the
    // obvious action meant the obvious action silently discarded the provenance —
    // and "net-new" is a false description of media made from an existing asset.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library \(linked\)/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({
      intent: 'derivative_of',
      sourceAssetIds: ['asset-source'],
    });
  });

  it('the default save is unlinked when no source is known', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({ intent: 'new_asset' });
    expect(post.mock.calls[0][1]).not.toHaveProperty('sourceAssetIds');
  });

  it('still allows saving unlinked on purpose', async () => {
    // Named explicitly so the choice is visible rather than implied by the absence
    // of a link.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save unlinked/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({ intent: 'new_asset' });
    expect(post.mock.calls[0][1]).not.toHaveProperty('sourceAssetIds');
  });

  it('renders nothing without a job id', () => {
    // The route is keyed on the job. Hidden rather than disabled: an always-dead
    // button on every card reads as a broken feature.
    const { container } = render(<GeneratedMediaSaveRow media={{ url: MEDIA.url }} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('offers no source-bearing intent without a source', () => {
    // Each is malformed without one and the route refuses it — offering an action
    // that cannot succeed is worse than not offering it.
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    expect(screen.queryByRole('button', { name: /representation/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /as version/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /unlinked/i })).toBeNull();
  });

  it('offers every intent when a source is known', () => {
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    expect(screen.getByRole('button', { name: /save to library \(linked\)/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /representation/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /as version/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /unlinked/i })).toBeInTheDocument();
  });

  it('offers none of them without a source', () => {
    // Each is malformed without one and the route refuses it.
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    expect(screen.queryByRole('button', { name: /representation/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /as version/i })).toBeNull();
  });
});

describe('representation_of', () => {
  it('claims the existing asset rather than a new one', async () => {
    // The core reads medialake-asset-id off the object and resolves an additive
    // representation — no second asset is minted.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /representation/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({
      intent: 'representation_of',
      sourceAssetIds: ['asset-source'],
    });
  });

  it('is not linked afterwards', async () => {
    // It attaches to the source asset itself, so there is no second asset to
    // relate. A DERIVED_FROM edge here would point an asset at itself.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'asset-source' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /representation/i }));
    await screen.findByRole('link', {}, { timeout: 6000 });
    expect(post).toHaveBeenCalledTimes(1);
  });
});

describe('version_of', () => {
  const TREE = {
    data: {
      representations: [
        { representationId: 'rep-1', purposes: ['source/original'] },
        { representationId: 'rep-2', purposes: ['proxy/viewing'] },
      ],
    },
  };

  it('asks which representation before copying anything', async () => {
    // The question has to be answered first: a save that landed bytes and then
    // failed to pick a target would leave an unattached object.
    get.mockResolvedValue(TREE);
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /as version/i }));
    expect(await screen.findByText(/which representation/i)).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('names each option by its purpose and says it becomes a new version', async () => {
    // A representation id is a random stub; the choice is between purposes.
    get.mockResolvedValue(TREE);
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /as version/i }));
    expect(await screen.findByRole('button', { name: /proxy\/viewing/ })).toHaveAccessibleName(
      /new version/
    );
    expect(screen.getByRole('button', { name: /source\/original/ })).toHaveAccessibleName(
      /new version/
    );
  });

  it('sends the chosen representation', async () => {
    get.mockResolvedValue(TREE);
    post.mockResolvedValue(SAVED);
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /as version/i }));
    await userEvent.click(await screen.findByRole('button', { name: /proxy\/viewing/ }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({
      intent: 'version_of',
      sourceAssetIds: ['asset-source'],
      representationId: 'rep-2',
    });
  });

  it('says so when the asset has no representation to version', async () => {
    get.mockResolvedValue({ data: { representations: [] } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /as version/i }));
    expect(await screen.findByText(/no representation to version/i)).toBeInTheDocument();
  });

  it('says so when the representations cannot be read', async () => {
    get.mockRejectedValue(new Error('boom'));
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /as version/i }));
    expect(await screen.findByText(/could not read/i)).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });

  it('can be cancelled without saving', async () => {
    get.mockResolvedValue(TREE);
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /as version/i }));
    await userEvent.click(await screen.findByRole('button', { name: /cancel/i }));
    expect(screen.getByRole('button', { name: /save to library/i })).toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();
  });
});

describe('linking a derivative', () => {
  it('writes DERIVED_FROM once the asset exists', async () => {
    // The core mints the asset and knows nothing about the relationship, so the
    // edge can only be written after registration — which is the other reason the
    // card polls rather than the route blocking.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'asset-new' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library \(linked\)/i }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2), { timeout: 6000 });
    expect(post.mock.calls[1][0]).toBe('assets/asset-new/relationships');
    expect(post.mock.calls[1][1]).toEqual({
      targetAssetId: 'asset-source',
      type: 'DERIVED_FROM',
    });
  });

  it('reports the link in the success line', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'asset-new' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library \(linked\)/i }));
    expect(
      await screen.findByRole('link', { name: /saved and linked/i }, { timeout: 6000 })
    ).toBeInTheDocument();
  });

  it('still reports the save when only the link fails', async () => {
    // The asset exists and is usable; claiming a link that is not there would be
    // worse, and reporting a failed save would be wrong.
    post.mockResolvedValueOnce(SAVED).mockRejectedValueOnce(new Error('no permission'));
    get.mockResolvedValue({ data: { assetId: 'asset-new' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library \(linked\)/i }));
    const link = await screen.findByRole('link', {}, { timeout: 6000 });
    expect(link).toHaveAccessibleName(/saved — open asset/i);
  });

  it('does not link an explicitly unlinked save', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'asset-new' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save unlinked/i }));
    await screen.findByRole('link', {}, { timeout: 6000 });
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('does not link an asset to itself', async () => {
    // representation_of and version_of resolve to the SOURCE asset, so a naive
    // link would be a self-edge.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'asset-source' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library \(linked\)/i }));
    await screen.findByRole('link', {}, { timeout: 6000 });
    expect(post).toHaveBeenCalledTimes(1);
  });
});

describe('what the row sends', () => {
  it('saves a net-new asset when nothing named a source', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][0]).toBe('models/jobs/job-abc/save');
    expect(post.mock.calls[0][1]).toMatchObject({ intent: 'new_asset', owner: 'shared' });
  });

  it('sends the source asset with a derivative save', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library \(linked\)/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({
      intent: 'derivative_of',
      sourceAssetIds: ['asset-source'],
    });
  });

  it('does not send a source asset on an unlinked save', async () => {
    // new_asset refuses a source; sending one would make the route reject a save
    // the user deliberately asked to be unlinked.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: {} });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['asset-source']} />);
    await userEvent.click(screen.getByRole('button', { name: /save unlinked/i }));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).not.toHaveProperty('sourceAssetIds');
  });
});

describe('waiting for the asset', () => {
  it('links to the asset once the connector registers it', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: '01a0605b77ec_8008f477f3f0' } });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));

    const link = await screen.findByRole('link', { name: /open asset/i }, { timeout: 6000 });
    expect(link).toHaveAttribute('href', '/assets/01a0605b77ec_8008f477f3f0');
  });

  it('polls the location it just wrote', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'a-1' } });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    await waitFor(() => expect(get).toHaveBeenCalled(), { timeout: 6000 });
    // A point read on the LOCPTR, not a search: a search is eventually
    // consistent and would report "not yet" for an asset that exists.
    // The asset service addresses the saved object by its storage root and key.
    expect(get.mock.calls[0][0]).toBe(
      'assets/by-location?rootId=c5ca63a5-02d6-5db7-8cc7-23d8a425fbca&key=' +
        encodeURIComponent('shared/default/generated/job-abc/0-image-0.png')
    );
  });

  it('keeps waiting through a 404', async () => {
    // The expected answer until the connector registers the object. Treating it
    // as failure would report every save as broken.
    post.mockResolvedValue(SAVED);
    get.mockRejectedValueOnce(new Error('Not Found')).mockResolvedValue({
      data: { assetId: 'a-1' },
    });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    expect(
      await screen.findByRole('link', { name: /open asset/i }, { timeout: 12000 })
    ).toBeInTheDocument();
  }, 15000);

  it('reports a held duplicate as held, not as success or failure', async () => {
    // The intake matched an existing asset and is quarantined. There is
    // deliberately no asset yet, so a link would 404 and a spinner would lie.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: null, pendingReview: true } });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    expect(await screen.findByText(/duplicate review/i, {}, { timeout: 6000 })).toBeInTheDocument();
    expect(screen.queryByRole('link')).toBeNull();
  });

  it('reports a failed save', async () => {
    post.mockRejectedValue(new Error('Job is failed; only a succeeded job has media to save'));
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    // The route's own reason, not a generic one: "still running" and "failed"
    // call for different things from the user.
    expect(await screen.findByText(/only a succeeded job/i)).toBeInTheDocument();
  });

  it('says so when the save reported no destination', async () => {
    // The copy succeeded but said nothing about where. Claiming success with
    // nothing to link to would be worse.
    post.mockResolvedValue({ data: { saved: [] } });
    render(<GeneratedMediaSaveRow media={MEDIA} />);
    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));
    expect(await screen.findByText(/destination was not reported/i)).toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });
});

/**
 * Several sources for one generation.
 *
 * A derivative composited from two assets derives from both. The single-target
 * intents cannot express that — `representation_of` and `version_of` each claim
 * the object IS, or extends, ONE asset — so they are withheld rather than
 * silently applied to the first source.
 */
describe('several source assets', () => {
  it('sends every source with the save', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: null } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['ast-1', 'ast-2']} />);

    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));

    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(post.mock.calls[0][1]).toMatchObject({
      intent: 'derivative_of',
      sourceAssetIds: ['ast-1', 'ast-2'],
    });
  });

  it('says how many it will link to', () => {
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['ast-1', 'ast-2', 'ast-3']} />);
    expect(screen.getByRole('button', { name: /linked to 3/i })).toBeInTheDocument();
  });

  it('withholds the single-target intents when several sources are named', () => {
    // Applying either to the first source would attach the artifact to an asset
    // the user did not choose, and the route refuses the request anyway.
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['ast-1', 'ast-2']} />);
    expect(screen.queryByRole('button', { name: /add as representation/i })).toBeNull();
    expect(screen.queryByRole('button', { name: /save as version/i })).toBeNull();
    // The derivative save and the explicit opt-out remain: both are well-formed
    // with several sources.
    expect(screen.getByRole('button', { name: /linked to 2/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /save unlinked/i })).toBeInTheDocument();
  });

  it('still offers the single-target intents for one source', () => {
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['ast-1']} />);
    expect(screen.getByRole('button', { name: /add as representation/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /save as version/i })).toBeInTheDocument();
  });

  it('links the registered asset to each source', async () => {
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'ast-new' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['ast-1', 'ast-2']} />);

    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));

    // One DERIVED_FROM per source: linking only the first would record half the
    // provenance and the card would still claim it was linked. The 6s budget is
    // the registration poll interval, as elsewhere in this file.
    await waitFor(
      () => {
        const links = post.mock.calls.filter(
          (call) => typeof call[0] === 'string' && call[0].includes('/relationships')
        );
        expect(links).toHaveLength(2);
      },
      { timeout: 6000 }
    );
    const links = post.mock.calls.filter(
      (call) => typeof call[0] === 'string' && call[0].includes('/relationships')
    );
    expect(
      links.map((call) => (call[1] as { targetAssetId: string }).targetAssetId).sort()
    ).toEqual(['ast-1', 'ast-2']);
  });

  it('does not link an asset to itself', async () => {
    // Defensive: if the registered asset somehow appears among its own sources,
    // an asset cannot derive from itself.
    post.mockResolvedValue(SAVED);
    get.mockResolvedValue({ data: { assetId: 'ast-1' } });
    render(<GeneratedMediaSaveRow media={MEDIA} sourceAssetIds={['ast-1']} />);

    await userEvent.click(screen.getByRole('button', { name: /save to library/i }));

    await waitFor(() => expect(get).toHaveBeenCalled(), { timeout: 6000 });
    const links = post.mock.calls.filter(
      (call) => typeof call[0] === 'string' && call[0].includes('/relationships')
    );
    expect(links).toHaveLength(0);
  });
});
