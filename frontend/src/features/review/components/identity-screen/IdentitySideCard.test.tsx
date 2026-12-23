/**
 * Tests for IdentitySideCard — one side of an identity question.
 *
 * A reviewer who may not read entities gets the name the question carries and no person
 * read; one who may gets the record, with a voice clip that opens at the voice's first
 * turn. A cluster side shows the evidence from its own asset.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const perm = vi.hoisted(() => ({ readEntity: true }));
const reads = vi.hoisted(() => ({
  entity: 0,
  faces: 0,
  voices: 0,
  rollups: 0,
  relationships: 0,
  linked: 0,
}));
/** The assets the person is linked to (an interview names them), by asset id. */
const linked = vi.hoisted(() => ({ rows: [] as string[], hasMore: false }));

vi.mock('@/authorization', () => ({
  usePermission: () => ({
    can: (action: string, subject: string) =>
      action === 'read' && subject === 'Entity' && perm.readEntity,
  }),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, values?: Record<string, unknown>) =>
      values ? `${key}:${Object.values(values).join('|')}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Link: ({ to, params, search, children, ...rest }: any) => (
    <a
      href={`${String(to).replace('$assetId', params?.assetId).replace('$entityId', params?.entityId)}${
        search?.t != null ? `?t=${search.t}` : ''
      }`}
      aria-label={rest['aria-label']}
    >
      {children}
    </a>
  ),
}));

vi.mock('@/features/asset-detail/api/playback', () => ({
  useSignedMediaKey: () => ({ data: undefined, isLoading: false }),
}));

const hourAsset = vi.hoisted(() => ({ failed: false }));

vi.mock('@/features/asset-detail/api/queries', () => ({
  useAsset: () =>
    hourAsset.failed
      ? { data: undefined, isError: true }
      : { data: { name: 'Morning Show' }, isError: false },
}));

vi.mock('@/features/asset-detail/api/segments', () => ({
  // The lane read waits for the asset read: with the asset unreadable it never answers.
  useNamespaceSegments: () =>
    hourAsset.failed
      ? { isSuccess: false, hasNextPage: false, isError: false, data: undefined }
      : { isSuccess: true, hasNextPage: false, isError: false, data: {} },
  segmentsFromPages: (data: unknown) =>
    data === undefined
      ? []
      : [
          {
            id: 't1',
            startMs: 9000,
            endMs: 9500,
            payload: { speakerAssignmentId: 'asg-1', speaker: 'spk_2' },
          },
          {
            id: 't2',
            startMs: 4000,
            endMs: 4500,
            payload: { speakerAssignmentId: 'asg-1', speaker: 'spk_2' },
          },
          {
            id: 't3',
            startMs: 1000,
            endMs: 1500,
            payload: { speakerAssignmentId: 'asg-1', speaker: 'spk_0' },
          },
        ],
}));

vi.mock('@/features/entities/api', () => ({
  totalScreenTimeMs: () => 0,
  useEntity: () => {
    reads.entity += 1;
    return {
      data: {
        id: 'ent-1',
        name: 'Example Anchor',
        entityTypeId: 'person',
        metadata: { nationality: 'Example' },
        assetCount: 1,
      },
      isLoading: false,
      isError: false,
    };
  },
  useEntityRollups: () => {
    reads.rollups += 1;
    return { data: { assets: [] }, isLoading: false };
  },
  useEntityFaces: () => {
    reads.faces += 1;
    return { data: { faceCount: 0, items: [] } };
  },
  usePersonVoices: () => {
    reads.voices += 1;
    return {
      data: [
        {
          globalSpeakerId: 'vs_1',
          appearances: [
            { hourAssetId: 'asset-hour', assignmentId: 'asg-1', hourSpeakerId: 'spk_2' },
          ],
        },
      ],
      isLoading: false,
    };
  },
  useEntityRelationships: () => {
    reads.relationships += 1;
    return { data: [] };
  },
  useSectionAssets: () => {
    reads.linked += 1;
    return {
      data: {
        items: linked.rows.map((assetId) => ({
          relationshipId: `rel-${assetId}`,
          assetId,
          relationshipType: 'has-participant',
          display: { title: assetId, assetType: 'video', tombstone: assetId === 'asset-gone' },
          predicates: {},
          metadata: {},
        })),
        pagination: { nextCursor: linked.hasMore ? 'next' : null, hasMore: linked.hasMore },
      },
    };
  },
  useEntityTypes: () => ({ data: [] }),
}));

vi.mock('@/features/entities/api/assetTitles', () => ({
  useAssetTitles: (ids: string[]) =>
    Object.fromEntries(ids.map((id) => [id, id === 'asset-hour' ? 'Morning Show' : id])),
}));

vi.mock('@/features/entities/components/IdentityBadges', () => ({
  IdentityBadges: () => null,
}));

vi.mock('@/features/entities/model/entityCard', () => ({
  entityCardColumnPaths: () => [],
  summaryColumns: () => [],
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, ...rest }: any) => (
    <button onClick={onPress} aria-label={rest['aria-label']} aria-pressed={rest['aria-pressed']}>
      {children}
    </button>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Avatar: ({ initials }: any) => <span data-testid="avatar">{initials}</span>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Badge: ({ children }: any) => <span>{children}</span>,
  Skeleton: () => <div data-testid="skeleton" />,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Surface: ({ children }: any) => <div>{children}</div>,
}));

import { IdentitySideCard } from './IdentitySideCard';

const person = { role: 'person', entityId: 'ent-1', name: 'Example Anchor' };

describe('IdentitySideCard', () => {
  beforeEach(() => {
    perm.readEntity = true;
    hourAsset.failed = false;
    linked.rows = [];
    linked.hasMore = false;
    for (const key of Object.keys(reads) as Array<keyof typeof reads>) reads[key] = 0;
  });

  it('still offers a voice clip, from the start, when the asset cannot be read', async () => {
    hourAsset.failed = true;
    const onPlay = vi.fn();
    render(
      <IdentitySideCard
        subject={person}
        evidence={[]}
        kind="voice.same_voice"
        playing={null}
        onPlay={onPlay}
      />
    );
    // No endless placeholder: the lane read will never answer, and the card knows it.
    expect(screen.queryByTestId('skeleton')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'IDENTITY_SCREEN.PLAY:asset-hour' }));
    expect(onPlay).toHaveBeenCalledWith({ assetId: 'asset-hour', timeMs: null });
  });

  it('reads no person record for a reviewer who may not read entities', () => {
    perm.readEntity = false;
    render(
      <IdentitySideCard
        subject={person}
        evidence={[]}
        kind="voice.same_voice"
        playing={null}
        onPlay={vi.fn()}
      />
    );
    expect(screen.getByRole('heading', { name: 'Example Anchor' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('IDENTITY_SCREEN.NO_ENTITY_ACCESS');
    expect(reads).toEqual({
      entity: 0,
      faces: 0,
      voices: 0,
      rollups: 0,
      relationships: 0,
      linked: 0,
    });
    // No way into a record they may not open.
    expect(screen.queryByText('IDENTITY_SCREEN.OPEN_PERSON')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('lists the assets a person is linked to when no face or voice places them', () => {
    // An interview names this person from a name card: links, no face or voice record.
    // Two links to one asset show it once; a deleted asset is left out; the voice's own
    // asset is not listed twice.
    linked.rows = ['asset-interview', 'asset-interview', 'asset-gone', 'asset-hour'];
    render(
      <IdentitySideCard
        subject={person}
        evidence={[]}
        kind="name.variant"
        playing={null}
        onPlay={vi.fn()}
      />
    );
    expect(screen.queryByText('IDENTITY_SCREEN.ASSETS_NONE')).not.toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: /asset-interview/ })).toHaveLength(1);
    expect(screen.queryByRole('link', { name: /asset-gone/ })).not.toBeInTheDocument();
    expect(
      screen.getAllByRole('link').filter((link) => /Morning Show/.test(link.textContent ?? ''))
    ).toHaveLength(2);
    // Each asset counted once: the voice's asset and the interview, not four links.
    expect(screen.getByText('IDENTITY_SCREEN.TOTAL_ASSETS:2')).toBeInTheDocument();
    expect(screen.queryByText(/ASSETS_MORE/)).not.toBeInTheDocument();
  });

  it('says the count is a floor while more links are unread', () => {
    linked.rows = ['asset-a', 'asset-b', 'asset-c', 'asset-d'];
    linked.hasMore = true;
    render(
      <IdentitySideCard
        subject={person}
        evidence={[]}
        kind="name.variant"
        playing={null}
        onPlay={vi.fn()}
      />
    );
    // The voice's asset and four linked ones, and more links to come.
    expect(screen.getByText('IDENTITY_SCREEN.TOTAL_ASSETS_AT_LEAST:5')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY_SCREEN.ASSETS_MORE_UNCOUNTED')).toBeInTheDocument();
  });

  it('names a person the question does not name, without their id', () => {
    perm.readEntity = false;
    render(
      <IdentitySideCard
        subject={{ role: 'person', entityId: 'ent-1' }}
        evidence={[]}
        kind="face.match"
        playing={null}
        onPlay={vi.fn()}
      />
    );
    expect(
      screen.getByRole('heading', { name: 'IDENTITY_SCREEN.PERSON_NO_NAME' })
    ).toBeInTheDocument();
    expect(screen.queryByText(/ent-1/)).not.toBeInTheDocument();
  });

  it('shows the record, and a voice clip at the first turn of that voice', async () => {
    const onPlay = vi.fn();
    render(
      <IdentitySideCard
        subject={person}
        evidence={[]}
        kind="voice.same_voice"
        playing={null}
        onPlay={onPlay}
      />
    );
    expect(reads.entity).toBeGreaterThan(0);
    expect(screen.getByText('Example')).toBeInTheDocument();
    expect(screen.getByText('IDENTITY_SCREEN.VOICE_CLIPS')).toBeInTheDocument();
    // The earliest turn of spk_2 under asg-1 is at 4 s: not spk_0's turn at 1 s.
    const play = screen.getByRole('button', { name: 'IDENTITY_SCREEN.PLAY_AT:Morning Show|00:04' });
    await userEvent.click(play);
    expect(onPlay).toHaveBeenCalledWith({ assetId: 'asset-hour', timeMs: 4000 });
    expect(
      screen.getByRole('link', { name: 'IDENTITY_SCREEN.OPEN_ASSET_AT:Morning Show|00:04' })
    ).toHaveAttribute('href', '/assets/asset-hour?t=4');
  });

  it('gives a cluster the evidence from the asset it was found in', async () => {
    const onPlay = vi.fn();
    render(
      <IdentitySideCard
        subject={{ role: 'cluster', clusterId: 'vs_7', hourAssetId: 'asset-hour' }}
        evidence={[
          { assetId: 'asset-hour', timeMs: 61000 },
          { assetId: 'asset-other', timeMs: 5000 },
        ]}
        kind="voice.same_voice"
        playing={null}
        onPlay={onPlay}
      />
    );
    expect(
      screen.getByRole('heading', { name: 'IDENTITY_QUEUE.VOICE_CLUSTER_LABEL:7' })
    ).toBeInTheDocument();
    expect(screen.getByText('IDENTITY_SCREEN.FOUND_AT')).toBeInTheDocument();
    expect(screen.queryByText('asset-other')).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole('button', { name: 'IDENTITY_SCREEN.PLAY_AT:Morning Show|01:01' })
    );
    expect(onPlay).toHaveBeenCalledWith({ assetId: 'asset-hour', timeMs: 61000 });
    expect(reads.entity).toBe(0);
  });
});
