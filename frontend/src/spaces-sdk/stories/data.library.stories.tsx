/**
 * Spaces SDK, data: read hooks for assets, search, collections and entities.
 * The API answers from fixtures; nothing leaves the browser.
 */
import type { Meta, StoryObj } from '@storybook/react';
import {
  useAsset,
  useAssetBrowse,
  useCollection,
  useCollectionItems,
  useCollections,
  useContentSearch,
  useEntities,
  useEntity,
} from '@medialake/spaces-sdk/data';
import { Surface } from '@medialake/spaces-sdk/ui';
import { makeCollection } from '@/features/collections/__tests__/fixtures';
import { StoryHost } from './StoryHost';
import { MODES } from './modes';

const meta: Meta = {
  title: 'Spaces SDK/Data/Read hooks',
  tags: ['autodocs'],
  parameters: {
    layout: 'padded',
    docs: {
      description: {
        component:
          'Read hooks only: `useAsset`, `useAssetBrowse`, `useContentSearch`, `useCollections`, `useCollection`, ' +
          '`useCollectionItems`, `useEntities` and `useEntity`. Each returns the usual query result.',
      },
    },
  },
};
export default meta;
type Story = StoryObj;

const PAGE = { hasMore: false, nextCursor: null };
const rawAsset = {
  assetId: 'a-1',
  tenantId: 't-1',
  inventoryId: 'inv-1',
  title: 'Interview take 2',
  assetType: 'video',
  status: 'active',
  version: 1,
  fileSize: null,
  createdAt: '2025-06-15T09:00:00Z',
  updatedAt: '2025-06-15T10:00:00Z',
  createdBy: 'u-1',
};
const searchPage = { items: [], facets: {}, pagination: PAGE, total: 0 };
const collection = makeCollection({ id: 'c-1', name: 'Travel Photos' });
const entity = {
  id: 'e-1',
  entityTypeId: 'person',
  name: 'Ada Lovelace',
  status: 'active',
  createdAt: '2025-01-01',
  updatedAt: '2025-06-15',
};

function Line({ label, value }: { label: string; value: string }) {
  return (
    <p>
      <b>{label}:</b> {value}
    </p>
  );
}

function Hooks() {
  const asset = useAsset('a-1');
  const browse = useAssetBrowse({
    sort: 'createdAt',
    order: 'desc',
    fields: [],
    params: { q: '' },
  });
  const search = useContentSearch({ query: 'sunset' }, { field: 'relevance', order: 'desc' });
  const collections = useCollections();
  const one = useCollection('c-1');
  const items = useCollectionItems('c-1');
  const entities = useEntities();
  const person = useEntity('e-1');
  const state = (q: { isLoading: boolean; isError: boolean }) =>
    q.isLoading ? 'loading' : q.isError ? 'error' : 'ready';
  return (
    <Surface
      variant="card"
      className="flex w-[28rem] flex-col gap-1 p-4 text-sm text-[var(--color-text)]"
    >
      <Line label="useAsset" value={`${state(asset)} ${asset.data?.assetId ?? ''}`} />
      <Line label="useAssetBrowse" value={state(browse)} />
      <Line label="useContentSearch" value={state(search)} />
      <Line
        label="useCollections"
        value={`${state(collections)} ${collections.data?.length ?? 0}`}
      />
      <Line label="useCollection" value={`${state(one)} ${one.data?.name ?? ''}`} />
      <Line label="useCollectionItems" value={state(items)} />
      <Line label="useEntities" value={`${state(entities)} ${entities.data?.length ?? 0}`} />
      <Line label="useEntity" value={`${state(person)} ${person.data?.name ?? ''}`} />
    </Surface>
  );
}

function Demo() {
  return (
    <StoryHost
      responses={[
        { match: /^GET \/v1\/assets\/a-1/, data: rawAsset },
        { match: /^POST \/v1\/search/, data: searchPage },
        { match: /^GET \/v1\/collections\/c-1\/items/, data: { items: [], pagination: PAGE } },
        { match: /^GET \/v1\/collections\/c-1/, data: collection },
        { match: /^GET \/v1\/collections/, data: { items: [collection], pagination: PAGE } },
        { match: /^GET \/v1\/entities\/e-1/, data: entity },
        { match: /^GET \/v1\/entities/, data: { items: [entity], pagination: PAGE } },
      ]}
    >
      <Hooks />
    </StoryHost>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
