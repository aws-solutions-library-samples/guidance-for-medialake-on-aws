/**
 * The left menu, rendered in a real browser.
 *
 * The rail's rules are unit-tested next door (which sections get a lane, which item a
 * route lights). This file covers what the menu LOOKS like for two users on a Collections
 * page: an administrator, who gets the Collections lane (All, then Types and Orphaned
 * under Manage), and a reader, who gets a plain Collections item and no lane.
 *
 * No network: the ability is given directly and the query cache starts empty with
 * fetching off, so every badge and profile read renders its empty state.
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { createMongoAbility } from '@casl/ability';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRouter,
} from '@tanstack/react-router';

import { AbilityContext } from '@/authorization/ability';
import type { Action, Subject } from '@/authorization';
import type { AppAbility } from '@/authorization/types';
import { LeftMenuSidebar } from './LeftMenuSidebar';

const StorySlot = createContext<ReactNode>(null);

function SlottedStory() {
  return <>{useContext(StorySlot)}</>;
}

const rootRoute = createRootRoute({ component: SlottedStory });

type Rule = { action: Action; subject: Subject | 'all' };

/** Every section an administrator sees, with both Collections administration pages. */
const ADMIN: Rule[] = [{ action: 'manage', subject: 'all' }];

/** A reader: may open collections, entities and reviews, and administer nothing. */
const READER: Rule[] = [
  { action: 'read', subject: 'Asset' },
  { action: 'read', subject: 'Collection' },
  { action: 'read', subject: 'Entity' },
  { action: 'read', subject: 'Review' },
];

function WithAppContext({
  rules,
  path,
  children,
}: {
  rules: Rule[];
  path: string;
  children: ReactNode;
}) {
  const router = useMemo(
    () =>
      createRouter({
        routeTree: rootRoute,
        history: createMemoryHistory({ initialEntries: [path] }),
      }),
    [path]
  );
  const ability = useMemo(() => createMongoAbility(rules) as AppAbility, [rules]);
  const queryClient = useMemo(
    () =>
      new QueryClient({
        // Nothing may fetch: there is no API behind a story.
        defaultOptions: { queries: { retry: false, enabled: false, staleTime: Infinity } },
      }),
    []
  );

  return (
    <StorySlot.Provider value={children}>
      <QueryClientProvider client={queryClient}>
        <AbilityContext.Provider value={ability}>
          {/* eslint-disable-next-line @typescript-eslint/no-explicit-any -- the memory
              router is not the app's registered router type, and typing it as such
              would require the generated route tree. */}
          <RouterProvider router={router as any} />
        </AbilityContext.Provider>
      </QueryClientProvider>
    </StorySlot.Provider>
  );
}

const meta: Meta<typeof LeftMenuSidebar> = {
  title: 'Layout/LeftMenuSidebar',
  component: LeftMenuSidebar,
  parameters: { layout: 'fullscreen' },
};

export default meta;

/** An administrator on Collection types: the lane is open and Types is lit. */
export const AdminOnCollectionTypes: StoryObj = {
  render: () => (
    <WithAppContext rules={ADMIN} path="/collections/types">
      <div className="min-h-screen bg-background">
        <LeftMenuSidebar />
      </div>
    </WithAppContext>
  ),
};

/** An administrator on Schema blocks: Metadata is lit, its lane shows Entities and Schema. */
export const AdminOnSchemaBlocks: StoryObj = {
  render: () => (
    <WithAppContext rules={ADMIN} path="/metadata/schema/blocks">
      <div className="min-h-screen bg-background">
        <LeftMenuSidebar />
      </div>
    </WithAppContext>
  ),
};

/** A reader on an entity: the rail names the one page they have, Entities, with no lane. */
export const ReaderOnAnEntity: StoryObj = {
  render: () => (
    <WithAppContext rules={READER} path="/metadata/entities/entity-1">
      <div className="min-h-screen bg-background">
        <LeftMenuSidebar />
      </div>
    </WithAppContext>
  ),
};

/** A reader on a collection: one Collections item, lit, and no lane. */
export const ReaderOnACollection: StoryObj = {
  render: () => (
    <WithAppContext rules={READER} path="/collections/collection-1">
      <div className="min-h-screen bg-background">
        <LeftMenuSidebar />
      </div>
    </WithAppContext>
  ),
};

/** An administrator on the identity screen: Review is lit and no lane opens. */
export const AdminOnIdentityReview: StoryObj = {
  render: () => (
    <WithAppContext rules={ADMIN} path="/review/identity">
      <div className="min-h-screen bg-background">
        <LeftMenuSidebar />
      </div>
    </WithAppContext>
  ),
};
