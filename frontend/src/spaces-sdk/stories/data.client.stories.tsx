/**
 * Spaces SDK, data: the typed API client, its error type and the resource-hook factory.
 * The API answers from fixtures; nothing leaves the browser.
 */
import { useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { useQuery } from '@tanstack/react-query';
import { ApiError, api, createResourceHooks } from '@medialake/spaces-sdk/data';
import { Button, Surface } from '@medialake/spaces-sdk/ui';
import { createQueryKeys } from '@/shared/api';
import { StoryHost } from './StoryHost';
import { MODES } from './modes';

const meta: Meta = {
  title: 'Spaces SDK/Data/API client',
  tags: ['autodocs'],
  parameters: {
    layout: 'padded',
    docs: {
      description: {
        component:
          '`api.get/post/put/delete` return the parsed JSON body and throw an `ApiError` on a failed status. ' +
          '`createResourceHooks` builds list and detail hooks for one resource path.',
      },
    },
  },
};
export default meta;
type Story = StoryObj;

interface Note {
  id: string;
  title: string;
  tenantId: string;
  createdAt: string;
  updatedAt: string;
}

const noteKeys = createQueryKeys<Record<string, unknown>>('story-notes');
const noteHooks = createResourceHooks<Note, Partial<Note>, Partial<Note>, Record<string, unknown>>({
  name: 'Note',
  basePath: 'notes',
  keys: noteKeys,
  keyField: 'id',
});

function Notes() {
  const list = noteHooks.useList();
  const direct = useQuery({
    queryKey: ['story-direct'],
    queryFn: () => api.get<{ data: Note }>('notes/n-1'),
  });
  const [failure, setFailure] = useState('none yet');
  return (
    <Surface
      variant="card"
      className="flex w-96 flex-col gap-2 p-4 text-sm text-[var(--color-text)]"
    >
      <p>
        List hook:{' '}
        {list.isLoading ? 'loading' : (list.data?.map((n) => n.title).join(', ') ?? 'empty')}
      </p>
      <p>Direct call: {direct.data?.data.title ?? 'loading'}</p>
      <Button
        size="sm"
        variant="outline"
        onPress={() =>
          api
            .get('missing')
            .catch((e: unknown) =>
              setFailure(ApiError.isApiError(e) ? `ApiError ${e.status}` : 'other')
            )
        }
      >
        Request something missing
      </Button>
      <p>Last failure: {failure}</p>
    </Surface>
  );
}

function Demo() {
  const note = {
    id: 'n-1',
    title: 'First note',
    tenantId: 't-1',
    createdAt: '2025-01-01T00:00:00Z',
    updatedAt: '2025-01-01T00:00:00Z',
  };
  return (
    <StoryHost
      responses={[
        { match: /^GET \/v1\/notes\/n-1/, data: note },
        {
          match: /^GET \/v1\/notes/,
          data: { items: [note], pagination: { hasMore: false, nextCursor: null } },
        },
      ]}
    >
      <Notes />
    </StoryHost>
  );
}

export const Overview: Story = { render: () => <Demo /> };
export const DarkGlass: Story = { render: () => <Demo />, globals: MODES.DarkGlass };
export const DarkSolid: Story = { render: () => <Demo />, globals: MODES.DarkSolid };
export const LightGlass: Story = { render: () => <Demo />, globals: MODES.LightGlass };
export const LightSolid: Story = { render: () => <Demo />, globals: MODES.LightSolid };
