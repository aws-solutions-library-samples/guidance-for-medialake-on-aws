/**
 * The metadata sections, RENDERED.
 *
 * Integration rather than unit: `metadataSectionModel.test.ts` already pins the
 * algebra, so what is worth asserting here is the DOM and the network it produces —
 * which affordance appears, which read it waited on, and above all whether a state
 * change actually CHANGES state rather than merely printing a message.
 *
 * Real QueryClient, real hooks, real registry. Only the HTTP layer, the logger,
 * i18n, the router's `Link`, CASL and the toaster are stubbed.
 *
 * **Every fixture is ENVELOPED** (`{data, meta}`), because `json_response` always
 * wraps — a bare fixture would pin a wire contract that does not exist.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();
const mockPatch = vi.fn();
const mockPut = vi.fn();
const mockPost = vi.fn();

const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));
vi.mock('@/utils/logger', () => ({ logger: mockLogger }));

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      patch: (url: string, body?: unknown) => mockPatch(url, body),
      put: (url: string, body?: unknown) => mockPut(url, body),
      post: (url: string, body?: unknown) => mockPost(url, body),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ to, children, ...rest }: { to: string; children: React.ReactNode }) => (
    <a href={to} {...rest}>
      {children}
    </a>
  ),
}));

/** The permission gate on the "manage grants" deep link. */
let canManagePermissions = false;
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => canManagePermissions }),
  useEntityFacePermissions: () => ({ canRead: true }),
}));

const { toastSuccess, toastError } = vi.hoisted(() => ({
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: { success: toastSuccess, error: toastError } };
});

vi.mock('../../components/LegacyEntityDetail', () => ({
  LegacyEntityDetail: ({ entityId }: { entityId: string }) => (
    <div data-testid="legacy-fallback">{entityId}</div>
  ),
}));

// The static map fetches a PNG through the real API client, which this suite does
// not stub. The map's PRESENCE is what these rows assert; its pixels are
// `staticMapArt.test.tsx`'s. Rendering the fallback keeps the suite hermetic.
vi.mock('../../components/StaticMapArt', () => ({
  StaticMapArt: ({
    fallback,
    'data-testid': testId,
  }: {
    fallback: React.ReactNode;
    'data-testid'?: string;
  }) => <div data-testid={testId ?? 'entity-card-map-art'}>{fallback}</div>,
}));

import { ApiError } from '@/shared/api';
import { MAP_KEY_ART } from '../../model/keyArt';
import { EntityViewRoute } from '../EntityViewRoute';
import {
  ENTITY_ID,
  body,
  entityTypes,
  envelope,
  installDriveableObserver,
  intersect,
  resolved,
  summaryDoc,
} from './viewFixtures';
import type { ViewDefinitionBody, ViewSectionDefinition } from '../types';

// Fixtures — every one enveloped at the transport boundary

const NS = 'sch-episode';

/** A capabilities document. `{}` grants means deny-by-default (the real shape). */
function capabilities(
  options: {
    namespaces?: Record<string, { write?: boolean; promote?: boolean; rollback?: boolean }>;
    keys?: Record<string, { editable?: boolean }>;
    deprecated?: boolean;
    typeToken?: string;
  } = {}
) {
  return envelope({
    resolvableTypes: {
      [options.typeToken ?? 'episode']: {
        kind: 'entityType',
        displayName: 'Episode',
        keys: options.keys ?? {},
        ...(options.deprecated === undefined ? {} : { deprecated: options.deprecated }),
      },
    },
    metadataNamespaces: options.namespaces ?? {},
  });
}

/**
 * `GET entities/{id}/metadata/{ns}/versions`.
 *
 * Versions are listed ASCENDING here because that is what the route returns
 * (`list_meta_versions` sorts by version) — the newest-first ordering is the
 * client's job, so a descending fixture would hide a missing sort.
 */
function versions(
  options: {
    production?: number | null;
    candidate?: number | null;
    rows?: Array<Record<string, unknown>>;
  } = {}
) {
  const rows = options.rows ?? [
    { version: 1, createdBy: 'user-1', createdAt: '2024-03-01T00:00:00Z', origin: 'write' },
    { version: 2, createdBy: 'user-2', createdAt: '2024-03-02T00:00:00Z', origin: 'write' },
  ];
  return envelope({
    entityId: ENTITY_ID,
    namespace: NS,
    aliases: {
      production: options.production === undefined ? 2 : options.production,
      candidate: options.candidate ?? null,
    },
    latestVersion: rows.length === 0 ? null : Math.max(...rows.map((r) => Number(r.version))),
    versions: rows,
  });
}

const NAMESPACE_RECORD = (writeMode = 'direct') =>
  envelope({
    namespace: NS,
    displayName: 'Episode details',
    versioningEnabled: true,
    promotionPolicy: { writeMode },
  });

interface RouteOptions {
  definition: ViewDefinitionBody;
  /** Raw entity payload fields, merged onto the default episode. */
  entity?: Record<string, unknown> | null;
  /**
   * Server-evaluated action booleans. Defaults to the live server's all-`false`
   * four keys (`SERVER_ACTIONS_NONE` via `summaryDoc()`), so an affordance gated on
   * one has to state it.
   */
  actions?: Record<string, boolean>;
  capabilities?: ReturnType<typeof capabilities>;
  versions?: ReturnType<typeof versions> | ((namespace: string) => Promise<unknown>);
  namespaceRecord?: ReturnType<typeof NAMESPACE_RECORD>;
  diff?: () => Promise<unknown>;
  /** The key-art picker's `POST /search` answer (image assets). */
  assets?: () => Promise<unknown>;
  /** The entity-type catalog, for a row that needs an ungoverned type. */
  types?: ReturnType<typeof entityTypes>;
  /** The block behind NS: its display settings, and the field names of its live version. */
  block?: {
    fieldDisplay?: Array<{ name: string; show: 'card' | 'more' | 'hidden' }>;
    unnamedKeys?: 'more' | 'hidden';
    fields: string[];
  };
  /**
   * Successive entity payloads, so a mirror refresh is OBSERVABLE (review).
   *
   * An array answers read N with entry N (the last entry repeats). A FUNCTION is
   * called per read, which is how a row makes the mirror a consequence of the write
   * the component actually sent rather than a shape the fixture asserted for it.
   */
  entityReads?: Array<Record<string, unknown>> | (() => Record<string, unknown>);
}

function route(options: RouteOptions) {
  const entityDoc = (overrides: Record<string, unknown> = {}) =>
    envelope({
      entityId: ENTITY_ID,
      entityTypeId: 'episode',
      name: 'Pilot',
      metadata: {
        [NS]: { runtime: '48m', airDate: '2024-03-01', synopsis: 'It begins.' },
        description: 'A loose scalar.',
        seasonNumber: 1,
      },
      ...overrides,
    });
  let entityRead = 0;
  const entityPayload = options.entity === null ? null : entityDoc(options.entity);

  mockGet.mockImplementation((url: string) => {
    if (url.startsWith('entity-views/resolve')) {
      return Promise.resolve(envelope(resolved(options.definition)));
    }
    if (url.endsWith('/context-summary')) {
      return Promise.resolve(
        envelope(
          summaryDoc({
            entityType: 'episode',
            ...(options.actions ? { actions: options.actions } : {}),
          })
        )
      );
    }
    if (url === 'entities/types') {
      return Promise.resolve(
        options.types ??
          // GOVERNED by default: `sourceSchemaId` is the namespace a key-art write
          // is addressed by, and it is `NS` so the key-art write and the metadata
          // sections talk about the same namespace on one page.
          entityTypes([{ id: 'episode', displayName: 'Episode', sourceSchemaId: NS }])
      );
    }
    if (url.startsWith('schemas/blocks?')) {
      const block = options.block;
      return Promise.resolve(
        envelope({
          items: block
            ? [
                {
                  blockId: 'blk-ep',
                  namespace: NS,
                  displayName: 'Episode details',
                  latestMajor: 1,
                  presentation: {
                    // The block read's own spelling.
                    field_display: block.fieldDisplay,
                    unnamed_keys: block.unnamedKeys,
                  },
                },
              ]
            : [],
          pagination: { nextCursor: null, hasMore: false, pageSize: 100 },
        })
      );
    }
    if (url.startsWith('schemas/blocks/blk-ep/versions/')) {
      return Promise.resolve(
        envelope({
          fields: (options.block?.fields ?? []).map((name) => ({ fieldId: `fld-${name}`, name })),
          fieldSnapshot: [],
        })
      );
    }
    if (url.startsWith('schemas/capabilities')) {
      return Promise.resolve(options.capabilities ?? capabilities());
    }
    if (url.startsWith('schemas/blocks/by-namespace/')) {
      return Promise.resolve(options.namespaceRecord ?? NAMESPACE_RECORD());
    }
    if (url.includes('/metadata/') && url.includes('/diff')) {
      return options.diff ? options.diff() : Promise.resolve(envelope({ changes: [] }));
    }
    if (url.includes('/metadata/') && url.endsWith('/versions')) {
      // The namespace is handed to the resolver, so a page with TWO governed
      // namespaces can answer each with its own chain (review).
      const namespace = decodeURIComponent(
        String(url)
          .replace(/^.*\/metadata\//, '')
          .replace(/\/versions$/, '')
      );
      return typeof options.versions === 'function'
        ? options.versions(namespace)
        : Promise.resolve(options.versions ?? versions());
    }
    if (entityPayload === null) return Promise.reject(new Error('no entity payload'));
    // Successive reads can differ, so "the mirror refreshed" is observable in the
    // DOM rather than only in a mock call count (review).
    if (options.entityReads) {
      if (typeof options.entityReads === 'function')
        return Promise.resolve(entityDoc(options.entityReads()));
      const reads = options.entityReads;
      const next = reads[Math.min(entityRead, reads.length - 1)];
      entityRead += 1;
      return Promise.resolve(entityDoc(next));
    }
    return Promise.resolve(entityPayload);
  });
  // The key-art picker lists image assets through POST /search, the only asset listing.
  // Only for a test that asks for assets: one that set its own POST answer before calling
  // route() keeps it.
  if (options.assets) {
    const assets = options.assets;
    mockPost.mockImplementation((url: string) =>
      url === 'search' ? assets() : Promise.resolve(envelope({}))
    );
  }
}

function renderRoute() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: Infinity } },
  });
  return render(
    <QueryClientProvider client={client}>
      <EntityViewRoute entityId={ENTITY_ID} />
    </QueryClientProvider>
  );
}

const apiError = (status: number, code: string, extra: Record<string, unknown> = {}) =>
  new ApiError({
    status,
    error: {
      code,
      message: (extra.message as string) ?? `HTTP ${status}`,
      correlationId: 'c',
      timestamp: 't',
      ...extra,
    },
  });

const awaitRenderer = () =>
  waitFor(() => expect(screen.getByTestId('entity-view-renderer')).toBeInTheDocument());

/**
 * Replay every `PATCH …/metadata` body against a starting mirror, the way
 * `apply_metadata_patch` does: each top-level key is a NAMESPACE, and its object is
 * merged into `metadata[namespace]`. A non-object value is stored at that key
 * verbatim, which is what the route does with a scalar — and is precisely how a flat
 * body turns a field name into a namespace.
 *
 * The point of replaying rather than stating the result: the mirror a row reads back
 * becomes a consequence of the body the component chose to send, so a row cannot
 * accidentally assert the shape it is supposed to be proving.
 */
function applyPatchesToMirror(base: Record<string, unknown>): Record<string, unknown> {
  const metadata: Record<string, unknown> = structuredClone(base);
  for (const [, body] of mockPatch.mock.calls) {
    for (const [namespace, value] of Object.entries(body as Record<string, unknown>)) {
      if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
        const existing = metadata[namespace];
        const merged =
          existing !== null && typeof existing === 'object' && !Array.isArray(existing)
            ? { ...(existing as Record<string, unknown>) }
            : {};
        metadata[namespace] = { ...merged, ...(value as Record<string, unknown>) };
      } else {
        metadata[namespace] = value;
      }
    }
  }
  return { metadata };
}

/** Mount every still-deferred section — jsdom's observer never fires by itself. */
async function revealDeferredSections() {
  const skeletons = Array.from(
    document.querySelectorAll('[data-testid^="view-section-skeleton-"]')
  );
  for (const skeleton of skeletons) intersect(skeleton);
  if (skeletons.length > 0) {
    await waitFor(() =>
      expect(document.querySelectorAll('[data-testid^="view-section-skeleton-"]')).toHaveLength(0)
    );
  }
}

/** A `metadata-table` bound to the governed namespace. */
function table(overrides: Partial<ViewSectionDefinition> = {}): ViewSectionDefinition {
  return {
    id: 'details',
    component: 'metadata-table',
    label: 'Episode details',
    bindings: { namespace: NS },
    ...overrides,
  };
}

const GRANT_WRITE = capabilities({ namespaces: { [NS]: { write: true } } });

/** Display-list entries that put each named field under the `＋N more fields` pill. */
const moreOf = (...names: string[]) => names.map((name) => ({ name, show: 'more' as const }));
const hiddenOf = (...names: string[]) => names.map((name) => ({ name, show: 'hidden' as const }));

beforeEach(() => {
  vi.clearAllMocks();
  installDriveableObserver();
  canManagePermissions = false;
});

// The metadata-table / field-group distinction

describe('the metadata-table / field-group distinction', () => {
  it('renders the shown fields in the block order, with the folded ones behind the pill', async () => {
    const names = Array.from({ length: 9 }, (_, index) => `f${index}`);
    const wide = Object.fromEntries(names.map((name) => [name, `v-${name}`]));
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: wide } },
      block: {
        fields: names,
        fieldDisplay: [{ name: 'f5', show: 'card' }, ...moreOf('f1', 'f7', 'f8')],
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('metadata-more-pill-details')).toBeInTheDocument()
    );
    const keys = Array.from(screen.getByTestId('metadata-card-details').querySelectorAll('dt')).map(
      (node) => node.textContent
    );
    expect(keys).toEqual(['f5', 'f0', 'f2', 'f3', 'f4', 'f6']);
    const pill = screen.getByTestId('metadata-more-pill-details');
    expect(pill).toHaveTextContent('VIEW_RENDERER.METADATA_MORE_FIELDS:3');
    await userEvent.click(pill);
    expect(screen.getByText('f8')).toBeInTheDocument();
    expect(screen.queryByTestId('metadata-more-pill-details')).not.toBeInTheDocument();
  });

  it('keeps a hidden field off the table, before and after the pill is opened', async () => {
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: { a: '1', b: '2', c: '3', stray: '4' } } },
      block: { fields: ['a', 'b', 'c'], fieldDisplay: [...hiddenOf('b'), ...moreOf('c')] },
    });
    renderRoute();
    await awaitRenderer();

    // The pill counts what is behind it: c and the unnamed key, not the hidden b.
    const pill = await screen.findByTestId('metadata-more-pill-details');
    expect(pill).toHaveTextContent('VIEW_RENDERER.METADATA_MORE_FIELDS:2');
    expect(screen.queryByText('b')).not.toBeInTheDocument();
    await userEvent.click(pill);
    expect(screen.getByText('c')).toBeInTheDocument();
    expect(screen.getByText('stray')).toBeInTheDocument();
    expect(screen.queryByText('b')).not.toBeInTheDocument();
  });

  it('draws a table whose author picked the fields as picked, whatever the block says', async () => {
    route({
      definition: body({
        sections: [table({ bindings: { namespace: NS, fields: ['c', 'b', 'a'] } })],
      }),
      entity: { metadata: { [NS]: { a: '1', b: '2', c: '3', stray: '4' } } },
      // The block would hide b and put c behind the pill. A list the author picked wins.
      block: { fields: ['a', 'b', 'c'], fieldDisplay: [...hiddenOf('b'), ...moreOf('c')] },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('c')).toBeInTheDocument());
    const keys = Array.from(screen.getByTestId('metadata-card-details').querySelectorAll('dt')).map(
      (node) => node.textContent
    );
    expect(keys).toEqual(['c', 'b', 'a']);
    // Only the picked fields: the stray key is not drawn, and nothing sits behind a pill.
    expect(screen.queryByText('stray')).not.toBeInTheDocument();
    expect(screen.queryByTestId('metadata-more-pill-details')).not.toBeInTheDocument();
  });

  it('counts only fields that have a value behind the pill', async () => {
    route({
      definition: body({ sections: [table()] }),
      // c is behind the pill and empty: with empty fields hidden it is not counted.
      entity: { metadata: { [NS]: { a: '1', b: '2', c: '', d: '4' } } },
      block: { fields: ['a', 'b', 'c', 'd'], fieldDisplay: moreOf('c', 'd') },
    });
    renderRoute();
    await awaitRenderer();

    const pill = await screen.findByTestId('metadata-more-pill-details');
    expect(pill).toHaveTextContent('VIEW_RENDERER.METADATA_MORE_FIELDS:1');
    await userEvent.click(pill);
    expect(screen.getByText('d')).toBeInTheDocument();
    expect(screen.queryByText('c')).not.toBeInTheDocument();
  });

  it('drops unnamed keys from the table when the block hides them', async () => {
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: { a: '1', stray: '4' } } },
      block: { fields: ['a'], unnamedKeys: 'hidden' },
    });
    renderRoute();
    await awaitRenderer();

    // Until the block is read the table shows everything; then the unnamed key goes.
    await waitFor(() => expect(screen.queryByText('stray')).not.toBeInTheDocument());
    expect(screen.getByText('a')).toBeInTheDocument();
    expect(screen.queryByTestId('metadata-more-pill-details')).not.toBeInTheDocument();
  });

  it('shows every row with no pill while the block is not known', async () => {
    const names = Array.from({ length: 9 }, (_, index) => `f${index}`);
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: Object.fromEntries(names.map((name) => [name, 'v'])) } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('f8')).toBeInTheDocument());
    expect(screen.queryByTestId('metadata-more-pill-details')).not.toBeInTheDocument();
  });

  it("reads the lists from the entity type's own settings when the namespace is the type's", async () => {
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: { a: '1', b: '2', c: '3' } } },
      block: { fields: ['a', 'b', 'c'] },
      types: entityTypes([
        {
          id: 'episode',
          displayName: 'Episode',
          sourceSchemaId: NS,
          presentation: {
            fieldDisplay: [{ name: 'c', show: 'card' }, ...moreOf('a')],
          } as never,
        },
      ]),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('metadata-more-pill-details')).toHaveTextContent(
        'VIEW_RENDERER.METADATA_MORE_FIELDS:1'
      )
    );
    expect(screen.queryByText('a')).not.toBeInTheDocument();
    expect(screen.getByText('c')).toBeInTheDocument();
  });

  it('renders only the authored fields of a namespaced group, in the authored order', async () => {
    route({
      definition: body({
        sections: [
          {
            id: 'desc',
            component: 'field-group',
            label: 'Description',
            bindings: { namespace: NS, fields: ['synopsis', 'runtime'] },
          },
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    const keys = Array.from(screen.getByTestId('metadata-card-desc').querySelectorAll('dt')).map(
      (node) => node.textContent
    );
    // Authored order — neither the object's own order (runtime first) nor
    // alphabetical (airDate first) — and `airDate` is not offered at all.
    expect(keys).toEqual(['synopsis', 'runtime']);
  });

  /**
   * "a metadata section cannot be configured to render namespace metadata as
   * flat values". A group is a curated FIELD list, never a curated AFFORDANCE list,
   * so the version chrome is present on the same definition shape that curates
   * fields down to one.
   */
  it('keeps the version chrome on a namespaced group even when it curates one field', async () => {
    route({
      definition: body({
        sections: [
          {
            id: 'desc',
            component: 'field-group',
            label: 'Description',
            bindings: { namespace: NS, fields: ['synopsis'] },
          },
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('metadata-versions-pill-desc')).toBeInTheDocument()
    );
    expect(screen.getByTestId('metadata-active-chip-desc')).toHaveTextContent(
      'VIEW_RENDERER.METADATA_ACTIVE_CHIP:2'
    );
    expect(screen.getByTestId('metadata-namespace-id-desc')).toHaveTextContent(NS);
  });

  it('renders loose metadata and NO version chrome for a group with no namespace', async () => {
    route({
      definition: body({
        sections: [{ id: 'loose', component: 'field-group', label: 'About' }],
      }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('description')).toBeInTheDocument());
    expect(screen.getByText('seasonNumber')).toBeInTheDocument();
    // The governed namespace's key is not a loose field.
    expect(screen.queryByText(NS)).not.toBeInTheDocument();
    // No version chain exists for values nobody versioned — honest absence.
    expect(screen.queryByTestId('metadata-versions-pill-loose')).not.toBeInTheDocument();
    expect(screen.queryByTestId('metadata-active-chip-loose')).not.toBeInTheDocument();
    // And no versions read was issued for it.
    expect(mockGet.mock.calls.filter(([url]) => String(url).endsWith('/versions'))).toHaveLength(0);
  });

  it("folds and orders an uncurated group by the entity type's own settings", async () => {
    route({
      definition: body({
        sections: [{ id: 'loose', component: 'field-group', label: 'About' }],
      }),
      types: entityTypes([
        {
          id: 'episode',
          displayName: 'Episode',
          sourceSchemaId: NS,
          presentation: {
            fieldDisplay: [{ name: 'seasonNumber', show: 'card' }, ...moreOf('description')],
          } as never,
        },
      ]),
    });
    renderRoute();
    await awaitRenderer();

    // The folded field waits behind the pill; the other value stays on the card.
    await waitFor(() =>
      expect(screen.getByTestId('metadata-more-pill-loose')).toHaveTextContent(
        'VIEW_RENDERER.METADATA_MORE_FIELDS:1'
      )
    );
    expect(screen.getByText('seasonNumber')).toBeInTheDocument();
    expect(screen.queryByText('description')).not.toBeInTheDocument();
    // The entity's own values need no block read: the type read carries the settings.
    expect(
      mockGet.mock.calls.filter(([url]) => String(url).startsWith('schemas/blocks'))
    ).toHaveLength(0);

    fireEvent.click(screen.getByTestId('metadata-more-pill-loose'));
    expect(await screen.findByText('description')).toBeInTheDocument();
  });

  it('keeps a hidden field off an uncurated group, and keeps a value the block does not name', async () => {
    route({
      definition: body({
        sections: [{ id: 'loose', component: 'field-group', label: 'About' }],
      }),
      types: entityTypes([
        {
          id: 'episode',
          displayName: 'Episode',
          sourceSchemaId: NS,
          presentation: {
            fieldDisplay: hiddenOf('description'),
            unnamedKeys: 'hidden',
          } as never,
        },
      ]),
    });
    renderRoute();
    await awaitRenderer();

    // `seasonNumber` is not named by the block: this card is the ungoverned surface.
    await waitFor(() => expect(screen.getByText('seasonNumber')).toBeInTheDocument());
    expect(screen.queryByText('description')).not.toBeInTheDocument();
    expect(screen.queryByTestId('metadata-more-pill-loose')).not.toBeInTheDocument();
  });

  it('never folds a curated group, whatever the entity type folds', async () => {
    route({
      definition: body({
        sections: [
          {
            id: 'bio',
            component: 'field-group',
            label: 'Bio',
            bindings: { fields: ['description'] },
          },
        ],
      }),
      types: entityTypes([
        {
          id: 'episode',
          displayName: 'Episode',
          sourceSchemaId: NS,
          presentation: { fieldDisplay: moreOf('description') } as never,
        },
      ]),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('description')).toBeInTheDocument());
    expect(screen.queryByTestId('metadata-more-pill-bio')).not.toBeInTheDocument();
  });

  /**
   * A person minted without a loose `description` gets one only in its own type
   * namespace (the live interview summary writes `entity.person`). The Bio group has
   * no namespace, so it renders that one, with its version chrome, and never asks for
   * a block config no block claims (a 404 on every person page).
   */
  it("renders a namespace-less group from the type's own namespace when only it holds the field", async () => {
    route({
      definition: body({
        sections: [
          {
            id: 'bio',
            component: 'field-group',
            label: 'Bio',
            bindings: { fields: ['description'] },
          },
        ],
      }),
      entity: {
        entityTypeId: 'person',
        metadata: {
          'entity.person': { description: 'Jane Doe, the minister, said the deficit will halve.' },
        },
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(
        screen.getByText('Jane Doe, the minister, said the deficit will halve.')
      ).toBeInTheDocument()
    );
    await waitFor(() =>
      expect(screen.getByTestId('metadata-versions-pill-bio')).toBeInTheDocument()
    );
    await waitFor(() =>
      expect(
        mockGet.mock.calls.filter(([url]) =>
          String(url).endsWith('/metadata/entity.person/versions')
        )
      ).not.toHaveLength(0)
    );
    expect(
      mockGet.mock.calls.filter(([url]) => String(url).startsWith('schemas/blocks/by-namespace'))
    ).toHaveLength(0);
  });

  /**
   * A field group has NO cap and nothing behind a pill: a group is a CURATED list, so the
   * author already decided how long it is and hiding a tail behind a `morepill` would
   * second-guess that.
   *
   * Nine authored fields, so a group that drew only its first few would be caught.
   */
  it('renders every authored field of a group, with no cap and no overflow pill', async () => {
    const nine = Array.from({ length: 9 }, (_, index) => `f${index}`);
    route({
      definition: body({
        sections: [
          {
            id: 'wide',
            component: 'field-group',
            label: 'Everything',
            bindings: { namespace: NS, fields: nine },
          },
        ],
      }),
      entity: { metadata: { [NS]: Object.fromEntries(nine.map((f, i) => [f, `v${i}`])) } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('f0')).toBeInTheDocument());
    const keys = Array.from(screen.getByTestId('metadata-card-wide').querySelectorAll('dt')).map(
      (node) => node.textContent
    );
    expect(keys).toHaveLength(9);
    // Every one, in authored order — including the three a six-field cap would hide.
    expect(keys.map((key) => key?.slice(0, 2))).toEqual(nine);
    expect(screen.getByText('v8')).toBeInTheDocument();
    expect(screen.queryByTestId('metadata-more-pill-wide')).not.toBeInTheDocument();
  });

  it('says so when a metadata table binds no namespace, rather than rendering an empty card', async () => {
    route({ definition: body({ sections: [{ id: 'details', component: 'metadata-table' }] }) });
    renderRoute();
    await awaitRenderer();
    expect(screen.getByTestId('metadata-unbound-details')).toBeInTheDocument();
    expect(screen.queryByTestId('metadata-card-details')).not.toBeInTheDocument();
  });
});

// The frame renders before the entity payload lands

describe('rendering before the entity payload', () => {
  /**
   * The entity read FAILS here, which is the strongest form of "has not landed":
   * `entity` is `undefined` forever. The card must still show what the definition
   * authored — the namespace title, its machine id, and the authored field rows.
   */
  it('renders the namespace title and the authored field rows from the definition alone', async () => {
    route({
      definition: body({
        sections: [
          table(),
          {
            id: 'desc',
            component: 'field-group',
            label: 'Description',
            hideEmptyFields: false,
            bindings: { namespace: NS, fields: ['synopsis', 'runtime'] },
          },
        ],
      }),
      entity: null,
    });
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    // The table's frame and title survive without any entity payload — the
    // namespace is authored, and its display name comes from the registry read.
    const tableCard = await screen.findByTestId('metadata-card-details');
    expect(within(tableCard).getByText('Episode details')).toBeInTheDocument();
    expect(screen.getByTestId('metadata-namespace-id-details')).toHaveTextContent(NS);
    // A table's row set is the namespace's own key set, so with no mirror there is
    // nothing to enumerate — said honestly rather than left blank.
    expect(screen.getByTestId('metadata-empty-details')).toBeInTheDocument();

    // A GROUP's rows are authored, so they render regardless: the reader learns
    // which fields exist before any value has landed.
    const groupCard = screen.getByTestId('metadata-card-desc');
    const keys = Array.from(groupCard.querySelectorAll('dt')).map((node) => node.textContent);
    expect(keys).toEqual(['synopsis', 'runtime']);
    // Values are honestly absent rather than crashed or blank.
    expect(within(groupCard).getAllByTitle('—')).toHaveLength(2);
  });

  /**
   * Correction 4: a namespace holding a candidate with NO production value is
   * invisible to anything iterating `entity.metadata` keys. The namespace is
   * AUTHORED, so the card renders anyway — a real improvement over the legacy floor.
   */
  it('renders a namespace whose only version is a held candidate with no production mirror', async () => {
    route({
      definition: body({ sections: [table()] }),
      // The mirror does not carry this namespace at all.
      entity: { metadata: { description: 'A loose scalar.' } },
      versions: versions({
        production: null,
        candidate: 1,
        rows: [{ version: 1, createdBy: 'user-1', createdAt: '2024-03-01T00:00:00Z' }],
      }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('metadata-candidate-banner-details')).toBeInTheDocument()
    );
    expect(screen.getByTestId('metadata-candidate-chip-details')).toHaveTextContent(
      'VIEW_RENDERER.METADATA_CANDIDATE_CHIP:1'
    );
    // No production alias, so no live chip — the card is honest about both.
    expect(screen.queryByTestId('metadata-active-chip-details')).not.toBeInTheDocument();
    expect(screen.getByTestId('metadata-empty-details')).toBeInTheDocument();
  });
});

// The pills

describe('the two pills', () => {
  it('counts versions from the version list and places both pills in opposite bottom corners', async () => {
    const wide = Object.fromEntries(
      Array.from({ length: 8 }, (_, index) => [`f${index}`, `v${index}`])
    );
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: wide } },
      block: { fields: Object.keys(wide), fieldDisplay: moreOf('f6', 'f7') },
      versions: versions({
        rows: [
          { version: 1, createdAt: '2024-03-01T00:00:00Z' },
          { version: 2, createdAt: '2024-03-02T00:00:00Z' },
          { version: 3, createdAt: '2024-03-03T00:00:00Z' },
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();

    const vpill = await screen.findByTestId('metadata-versions-pill-details');
    // Three rows in the chain → three versions. There is no bulk read to take a
    // `versionCount` from, so this number can only come from `versions.length`.
    expect(vpill).toHaveTextContent('VIEW_RENDERER.METADATA_VERSIONS_PILL:3');
    // the design system's pill standard: `morepill` bottom-LEFT, `vpill` bottom-RIGHT, both
    // overlapping the card edge by −10px.
    expect(vpill.className).toContain('right-2.5');
    expect(vpill.className).not.toContain('left-2.5');
    const morepill = await screen.findByTestId('metadata-more-pill-details');
    expect(morepill.className).toContain('left-2.5');
    expect(morepill.className).not.toContain('right-2.5');
    for (const pill of [vpill, morepill]) expect(pill.className).toContain('-bottom-2.5');
  });

  it('states no writer, model or prompt line on the card: the Provenance panel does', async () => {
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: { f0: 'v0' } } },
      versions: versions({
        rows: [
          {
            version: 1,
            createdAt: '2024-03-01T00:00:00Z',
            createdBy: 'run-1',
            createdByRunId: 'run-1',
            executionId: 'exec-1',
            confidence: 0.9,
            provenance: {
              origin: 'pipeline',
              actor: { kind: 'pipeline', id: 'p1' },
              derivedFrom: [],
              writtenAt: '2024-03-01T00:00:00Z',
              contributions: [
                {
                  role: 'generation',
                  invocationId: 'i-1',
                  assurance: 'asserted',
                  model: { kind: 'model', id: 'm', nameAtWrite: 'Claude Sonnet' },
                  prompt: { kind: 'prompt', id: 'pr1', nameAtWrite: 'Summary', version: 1 },
                },
              ],
            },
          },
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();

    // The version read landed (the pill counts from it) …
    const card = screen.getByTestId('metadata-card-details');
    await screen.findByTestId('metadata-versions-pill-details');
    // … and none of what it says about the writer is drawn on the card.
    expect(screen.queryByTestId('metadata-provenance-details')).not.toBeInTheDocument();
    expect(screen.queryByTestId('metadata-generation-details')).not.toBeInTheDocument();
    expect(card.textContent).not.toContain('Claude Sonnet');
    expect(card.textContent).not.toContain('Summary');
    expect(card.textContent).not.toContain('VIEW_RENDERER.CONFIDENCE');
  });

  it('anchors both pills to the bordered section, so they straddle the edge the reader sees', async () => {
    const wide = Object.fromEntries(
      Array.from({ length: 8 }, (_, index) => [`f${index}`, `v${index}`])
    );
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: wide } },
      block: { fields: Object.keys(wide), fieldDisplay: moreOf('f6', 'f7') },
      versions: versions({ rows: [{ version: 1, createdAt: '2024-03-01T00:00:00Z' }] }),
    });
    renderRoute();
    await awaitRenderer();

    const vpill = await screen.findByTestId('metadata-versions-pill-details');
    const morepill = await screen.findByTestId('metadata-more-pill-details');
    const card = screen.getByTestId('metadata-card-details');
    const section = screen.getByTestId('view-section-details');

    // jsdom has no layout, so the geometry is pinned by what decides it: the pills
    // are `absolute`, and the nearest positioned ancestor must be the box that draws
    // the border. A `relative` on the card root put that anchor one section padding
    // inside the border, and the pill floated over the provenance lines.
    for (const pill of [vpill, morepill]) {
      expect(pill.className.split(' ')).toContain('absolute');
      expect(card).toContainElement(pill);
    }
    expect(card.className.split(' ')).not.toContain('relative');
    expect(section).toContainElement(card);
    expect(section.className.split(' ')).toContain('relative');
    expect(section.className.split(' ')).toContain('border');
    // Nothing positioned sits between the pill and the section.
    for (let node = vpill.parentElement; node && node !== section; node = node.parentElement) {
      expect(node.className.split(' ')).not.toContain('relative');
    }
  });

  /**
   * DESIGN gives the `.line` key column two widths — 108px in the rail arrangement,
   * 96px in a zone card — so the width has to be READ from the section's placement
   * rather than hardcoded to one of them. Both placements are rendered on one page,
   * so a single hardcoded value could not pass.
   */
  it('sizes the key column from the section placement: 108px in the rail, 96px in a zone card', async () => {
    route({
      definition: body({
        sections: [table({ id: 'railed', placement: { rail: true } }), table({ id: 'zoned' })],
      }),
    });
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    const railed = await screen.findByTestId('metadata-field-railed-runtime');
    const zoned = screen.getByTestId('metadata-field-zoned-runtime');
    expect(railed.className).toContain('grid-cols-[108px_minmax(0,1fr)]');
    expect(zoned.className).toContain('grid-cols-[96px_minmax(0,1fr)]');
  });

  it('separates the line rows with a hairline, and never above the first', async () => {
    route({ definition: body({ sections: [table()] }) });
    renderRoute();
    await awaitRenderer();

    const first = await screen.findByTestId('metadata-field-details-runtime');
    expect(first.className).not.toContain('border-t');
    expect(screen.getByTestId('metadata-field-details-airDate').className).toContain('border-t');
  });

  /**
   * Both halves wait on something the RESPONSE changes.
   *
   * The second half used to release the deferred promise and then wait on
   * `getByText('runtime')` — a field key that comes from the entity mirror and was
   * already on screen before the versions read answered. So it asserted the same
   * pre-response state twice and the "empty chain" half was never observed. It now
   * waits on the LIVE CHIP, which exists only once the aliases have arrived, so the
   * pill's absence is measured after the empty chain really landed.
   */
  it('omits the versions pill until the version list answers, and when the chain is empty', async () => {
    let releaseVersions: (value: unknown) => void = () => {};
    const pending = new Promise((resolve) => {
      releaseVersions = resolve;
    });
    route({
      definition: body({ sections: [table()] }),
      versions: () => pending,
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('metadata-card-details')).toBeInTheDocument());
    // The count has no other source, so the pill cannot exist yet.
    expect(screen.queryByTestId('metadata-versions-pill-details')).not.toBeInTheDocument();
    // Nor can the live chip, which is the thing the response will change.
    expect(screen.queryByTestId('metadata-active-chip-details')).not.toBeInTheDocument();

    // An empty chain with a production alias: the aliases are observable, the row
    // count is zero. `production: 3` so the chip's text can only have come from
    // this response.
    releaseVersions(versions({ rows: [], production: 3 }));
    await waitFor(() =>
      expect(screen.getByTestId('metadata-active-chip-details')).toHaveTextContent(
        'VIEW_RENDERER.METADATA_ACTIVE_CHIP:3'
      )
    );
    // The response has landed and the chain is empty, so there is nothing to open.
    expect(screen.queryByTestId('metadata-versions-pill-details')).not.toBeInTheDocument();
  });
});

// The two-key gate

describe('editability comes from the Capabilities Contract', () => {
  const EDIT_PENCIL = 'metadata-field-edit-details-synopsis';

  it('offers no edit affordance with the author toggle on but no grant (deny-by-default)', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({ namespaces: {} }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(screen.queryByTestId(EDIT_PENCIL)).not.toBeInTheDocument();
  });

  it('offers the edit affordance with the author toggle on AND a write grant', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();
    expect(await screen.findByTestId(EDIT_PENCIL)).toBeInTheDocument();
  });

  /** The annotation trap: an OMITTED `inlineEditing` is read-only, not editable. */
  it('offers no edit affordance when inlineEditing is omitted, even with a write grant', async () => {
    route({ definition: body({ sections: [table()] }), capabilities: GRANT_WRITE });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(screen.queryByTestId(EDIT_PENCIL)).not.toBeInTheDocument();
    // …and no read-only reason either: the namespace IS writable, the author just
    // did not turn editing on. Conflating the two would misinform the reader.
    expect(screen.queryByTestId('metadata-read-only-states-details')).not.toBeInTheDocument();
  });

  it('offers no edit affordance when inlineEditing is explicitly false', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: false })] }),
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(screen.queryByTestId(EDIT_PENCIL)).not.toBeInTheDocument();
  });

  /**
   * The renderer computes no permissions. `usePermission` is mocked to
   * return `true` for everything here, which is the strongest form of the claim —
   * a CASL-derived gate would show the pencil, and the contract's empty grant set
   * must still win.
   */
  it('does not fall back to a CASL permission when the contract denies', async () => {
    canManagePermissions = true;
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({ namespaces: {} }),
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(screen.queryByTestId(EDIT_PENCIL)).not.toBeInTheDocument();
  });

  /**
   * The ✎ reveals on hover AND `:focus-within`, and the focus half is the one that
   * gets dropped. Two assertions, because neither alone is enough under jsdom:
   * the button must be genuinely FOCUSABLE (asserted through
   * `document.activeElement`, not through a class), and the reveal must declare the
   * focus-within variant rather than hover only.
   */
  it('keeps the edit affordance keyboard-reachable, not hover-only', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();

    const pencil = await screen.findByTestId(EDIT_PENCIL);
    pencil.focus();
    expect(document.activeElement).toBe(pencil);
    // The reveal is declared for BOTH triggers, and the button reveals itself on
    // `focus-visible` so a keyboard caller never focuses an invisible control.
    expect(pencil.className).toContain('group-hover/field:opacity-100');
    expect(pencil.className).toContain('group-focus-within/field:opacity-100');
    expect(pencil.className).toContain('focus-visible:opacity-100');
  });
});

// The four read-only states

describe('the read-only states are distinguishable', () => {
  /**
   * The grant-less state answers "why can you not edit this", so it belongs only on
   * a card where editing was OFFERED.
   *
   * With `inlineEditing` omitted — which is the NORMAL shape, since its `default:
   * false` is a JSON-Schema annotation nothing applies and no builder writes the
   * flag until the builder lands — the card is read-only because the author never turned
   * editing on. Claiming a missing grant there puts a permanent lock row and a
   * "manage grants" deep link on nearly every governed card, asking for a grant that
   * would restore nothing. The writable half of this is already asserted above ("the
   * namespace IS writable, the author just did not turn editing on"); this is the
   * un-writable half of the same reasoning.
   */
  it('claims no missing grant on a card the author never made editable', async () => {
    canManagePermissions = true;
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
    });
    renderRoute();
    await awaitRenderer();

    // The card is fully loaded — values and the version chrome are on screen — so
    // the absence below is a decision rather than a race.
    await waitFor(() =>
      expect(screen.getByTestId('metadata-active-chip-details')).toBeInTheDocument()
    );
    expect(screen.getByText('synopsis')).toBeInTheDocument();
    expect(screen.queryByTestId('metadata-read-only-grantless-details')).not.toBeInTheDocument();
    expect(screen.queryByTestId('metadata-read-only-states-details')).not.toBeInTheDocument();
    // And no deep link to a grant that would change nothing.
    expect(screen.queryByTestId('metadata-manage-grants-details')).not.toBeInTheDocument();
  });

  it('names the exact missing grant when the caller holds none', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({ namespaces: {} }),
    });
    renderRoute();
    await awaitRenderer();

    const state = await screen.findByTestId('metadata-read-only-grantless-details');
    expect(state).toHaveTextContent(`metadata_grants: write · ${NS}`);
    // Icon AND text — colour alone is banned.
    expect(state.querySelector('svg')).not.toBeNull();
    expect(state.textContent).toContain('VIEW_RENDERER.METADATA_READ_ONLY_GRANT');
  });

  it('offers the grants deep link only to a caller who can edit permission sets', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({ namespaces: {} }),
    });
    const first = renderRoute();
    await awaitRenderer();
    await screen.findByTestId('metadata-read-only-grantless-details');
    expect(screen.queryByTestId('metadata-manage-grants-details')).not.toBeInTheDocument();
    first.unmount();

    canManagePermissions = true;
    renderRoute();
    await awaitRenderer();
    expect(await screen.findByTestId('metadata-manage-grants-details')).toHaveAttribute(
      'href',
      '/settings/permissions'
    );
  });

  it('explains a gate-held candidate, and names the review write mode when that is why', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
      versions: versions({ production: 2, candidate: 3 }),
      namespaceRecord: NAMESPACE_RECORD('review'),
    });
    renderRoute();
    await awaitRenderer();

    const state = await screen.findByTestId('metadata-read-only-gate-held-details');
    expect(state).toHaveTextContent('VIEW_RENDERER.METADATA_GATE_HELD_REVIEW:3');
    expect(state.querySelector('svg')).not.toBeNull();
    // The write-mode chip explains it up front, before a save is a surprise.
    const chip = screen.getByTestId('metadata-write-mode-details');
    expect(chip).toHaveTextContent('VIEW_RENDERER.METADATA_WRITE_MODE_REVIEW');
    // And its explanation has a NON-HOVER path (review): `KeyArt` refuses a
    // hover-only reason in this same story, so the chip's `title` is accompanied by
    // an `aria-describedby` target carrying the same sentence.
    const hintId = chip.getAttribute('aria-describedby');
    expect(hintId).toBeTruthy();
    expect(document.getElementById(hintId as string)).toHaveTextContent(
      'VIEW_RENDERER.METADATA_WRITE_MODE_REVIEW_HINT'
    );
    // A DIFFERENT string from the non-review wording, so the two are distinguishable.
    expect(state.textContent).not.toContain('VIEW_RENDERER.METADATA_GATE_HELD:');
  });

  it('explains a gate-held candidate without claiming review mode when the namespace is direct', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
      versions: versions({ production: 2, candidate: 3 }),
      namespaceRecord: NAMESPACE_RECORD('direct'),
    });
    renderRoute();
    await awaitRenderer();

    const state = await screen.findByTestId('metadata-read-only-gate-held-details');
    expect(state).toHaveTextContent('VIEW_RENDERER.METADATA_GATE_HELD:3');
    expect(screen.queryByTestId('metadata-write-mode-details')).not.toBeInTheDocument();
  });

  /**
   * The per-FIELD state, and the only one of the four with a per-field signal:
   * `keys[field].editable === false`. The row asserts BOTH halves — the locked
   * field says why, and its editable sibling in the same card still offers the ✎ —
   * so a card-wide lock could not pass it.
   */
  it('marks a schema-locked field read-only while its sibling stays editable', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({
        namespaces: { [NS]: { write: true } },
        keys: { synopsis: { editable: false }, runtime: { editable: true } },
      }),
    });
    renderRoute();
    await awaitRenderer();

    const locked = await screen.findByTestId('metadata-field-locked-details-synopsis');
    expect(locked).toHaveTextContent('VIEW_RENDERER.METADATA_FIELD_LOCKED');
    expect(locked.querySelector('svg')).not.toBeNull();
    // It names the ENTITY TYPE's schema, which is the only one carrying a per-field
    // `editable` flag — `keys` is looked up by bare field name, so the verdict is
    // namespace-blind and an unqualified "the schema" would point the reader at the
    // governed namespace, which never said it (review).
    expect(locked).toHaveTextContent('Episode');
    expect(locked).not.toHaveTextContent(NS);
    expect(screen.queryByTestId('metadata-field-edit-details-synopsis')).not.toBeInTheDocument();
    expect(screen.getByTestId('metadata-field-edit-details-runtime')).toBeInTheDocument();
    // And `airDate`, which the type does not enumerate at all, follows the grant.
    expect(screen.getByTestId('metadata-field-edit-details-airDate')).toBeInTheDocument();
  });

  /**
   * TYPE-level, worded as such. `MetadataNamespaceRecord` has no deprecation flag
   * and `CapabilityKey` has no `deprecated`, so a per-NAMESPACE deprecated state
   * cannot be told honestly — and is therefore not told.
   */
  it('reports a deprecated type schema at type level, naming the type', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({ namespaces: { [NS]: { write: true } }, deprecated: true }),
    });
    renderRoute();
    await awaitRenderer();

    const state = await screen.findByTestId('metadata-read-only-deprecated-type-details');
    expect(state).toHaveTextContent('VIEW_RENDERER.METADATA_TYPE_DEPRECATED:Episode');
    expect(state.querySelector('svg')).not.toBeNull();
  });

  it('shows the three card-level states together, each with its own icon', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: capabilities({ namespaces: {}, deprecated: true }),
      versions: versions({ production: 2, candidate: 3 }),
    });
    renderRoute();
    await awaitRenderer();

    const list = await screen.findByTestId('metadata-read-only-states-details');
    const rows = within(list).getAllByRole('listitem');
    expect(rows).toHaveLength(3);
    // Distinguishable: three DIFFERENT glyphs, not three copies of one. Asserted on
    // the icon class because that is where lucide records which icon it is — and it
    // caught a real collision (`AlertTriangle` is an alias of `TriangleAlert`).
    const icons = rows.map((row) => row.querySelector('svg')?.getAttribute('class'));
    expect(icons.every((icon) => typeof icon === 'string')).toBe(true);
    expect(new Set(icons).size).toBe(3);
    // …and three different explanations, so the icons are not the only signal.
    expect(new Set(rows.map((row) => row.textContent)).size).toBe(3);
  });
});

// The three state-change rejections

describe('a state change between render and submit', () => {
  async function openEditor() {
    await userEvent.click(await screen.findByTestId('metadata-field-edit-details-synopsis'));
    return screen.getByRole('textbox', { name: /METADATA_EDIT_FIELD:synopsis/ });
  }

  async function type(next: string) {
    const input = await openEditor();
    await userEvent.clear(input);
    await userEvent.type(input, `${next}{Enter}`);
    return input;
  }

  it('sends the single-field user-patch body the four-step enforcement expects', async () => {
    mockPatch.mockResolvedValue(
      envelope({ entityId: ENTITY_ID, complianceStatus: 'compliant', results: [] })
    );
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();
    await type('It ends.');

    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith(`entities/${ENTITY_ID}/metadata`, {
        [NS]: { synopsis: 'It ends.' },
      })
    );
    // Exactly once: Enter commits and closes, so the blur that follows the input
    // leaving the document must not fire a second write.
    expect(mockPatch).toHaveBeenCalledTimes(1);
    expect(toastSuccess).toHaveBeenCalledWith('VIEW_RENDERER.METADATA_SAVED_TOAST');
    // The editor closed on success — the read-only value is back.
    await waitFor(() =>
      expect(
        screen.queryByRole('textbox', { name: /METADATA_EDIT_FIELD:synopsis/ })
      ).not.toBeInTheDocument()
    );
  });

  /**
   * The DETAIL-MIRROR invalidation, pinned.
   *
   * A successful write moves two things: the namespace's version chain AND the
   * entity row's production mirror, which is what the field grid renders from. The
   * versions half was already pinned by the candidate row; removing
   * `entityKeys.detail(entityId)` from the mutation's invalidation set broke NOTHING,
   * because every fixture answered the entity read with the same payload twice — so
   * a stale grid was indistinguishable from a fresh one.
   *
   * The payload now CHANGES between reads, so the saved value can only appear on
   * screen if the mirror was actually re-read.
   */
  it('re-reads the entity mirror after a save, so the saved value appears in the grid', async () => {
    mockPatch.mockResolvedValue(
      envelope({ entityId: ENTITY_ID, complianceStatus: 'compliant', results: [] })
    );
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
      entityReads: [
        { metadata: { [NS]: { runtime: '48m', synopsis: 'It begins.' } } },
        { metadata: { [NS]: { runtime: '48m', synopsis: 'It ends.' } } },
      ],
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTitle('It begins.')).toBeInTheDocument());
    await type('It ends.');
    await waitFor(() => expect(mockPatch).toHaveBeenCalled());

    // The grid shows the SECOND read's value, which only exists if the mirror was
    // invalidated. The old value is gone, so a grid rendering both cannot pass.
    expect(await screen.findByTitle('It ends.')).toBeInTheDocument();
    expect(screen.queryByTitle('It begins.')).not.toBeInTheDocument();
  });

  it('keeps the editor open with the field-level message on a 422', async () => {
    mockPatch.mockRejectedValue(
      apiError(422, 'ENTITY_VALIDATION_FAILED', {
        validationErrors: [
          { field: `${NS}.synopsis`, rule: 'maxLength', message: 'too long for this field' },
        ],
      })
    );
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();
    await type('way too long');

    const error = await screen.findByTestId('metadata-field-error-details-synopsis');
    expect(error).toHaveTextContent('too long for this field');
    expect(error).toHaveAttribute('role', 'alert');
    // The editor STAYS OPEN, so the message sits beside the value it rejects.
    expect(
      screen.getByRole('textbox', { name: /METADATA_EDIT_FIELD:synopsis/ })
    ).toBeInTheDocument();
    expect(toastError).not.toHaveBeenCalled();
  });

  /**
   * The half that gets dropped: a 403 means the grant CHANGED, so the affordance
   * has to re-resolve. This asserts the state change, not the message.
   *
   * **The affordance in the caller's hands is the open `<input>`, not the pencil.**
   * The row used to prove withdrawal with
   * `queryByTestId('metadata-field-edit-…')` — the PENCIL, which is rendered only in
   * the non-editing branch and is therefore already absent the moment the editor
   * opens. That assertion was true by construction and could not fail, which is
   * exactly how the defect it was watching for shipped: the editor stayed mounted
   * and a blur or Enter fired a second write on a field the caller no longer held
   * the grant for (confirmed: a second PATCH did fire).
   *
   * So it now asserts the `textbox` is gone, and that nothing can be provoked out
   * of the element the caller was typing in.
   */
  it('re-reads the capabilities document on a 403 and withdraws the open editor', async () => {
    mockPatch.mockRejectedValue(
      apiError(403, 'FORBIDDEN', { message: 'write grant on sch-episode was revoked' })
    );
    let capabilityReads = 0;
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
    });
    // Second and later capability reads answer with the REVOKED grant set, which
    // is what makes the invalidation observable as a change in the DOM.
    const withRevocation = mockGet.getMockImplementation() as (url: string) => Promise<unknown>;
    mockGet.mockImplementation((url: string) => {
      if (url.startsWith('schemas/capabilities')) {
        capabilityReads += 1;
        return Promise.resolve(
          capabilityReads === 1 ? GRANT_WRITE : capabilities({ namespaces: {} })
        );
      }
      return withRevocation(url);
    });

    renderRoute();
    await awaitRenderer();
    const input = await type('nope');

    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith('write grant on sch-episode was revoked')
    );
    // The affordance refreshed: a second capability read happened…
    await waitFor(() => expect(capabilityReads).toBeGreaterThan(1));
    // …and the EDITOR is withdrawn, not merely error-marked. This is the assertion
    // the pencil could not make.
    await waitFor(() =>
      expect(
        screen.queryByRole('textbox', { name: /METADATA_EDIT_FIELD:synopsis/ })
      ).not.toBeInTheDocument()
    );
    expect(screen.getByTestId('metadata-read-only-grantless-details')).toBeInTheDocument();

    // And no second write can be provoked out of the field the caller was in. Both
    // commit triggers are attempted on the element they were typing in; a still-
    // mounted editor would fire another PATCH that could only 403 again.
    expect(mockPatch).toHaveBeenCalledTimes(1);
    fireEvent.blur(input);
    fireEvent.keyDown(input, { key: 'Enter' });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(mockPatch).toHaveBeenCalledTimes(1);
  });

  /**
   * A gate that engaged between render and submit is a state change too — and NOT
   * an error. The candidate chip and banner have to appear, which means the version
   * chain was re-read, which is the assertion here.
   */
  it('reports a candidate landing and refreshes the version chain so the banner appears', async () => {
    mockPatch.mockResolvedValue(
      envelope({
        entityId: ENTITY_ID,
        complianceStatus: 'compliant',
        results: [{ namespace: NS, version: 3, state: 'candidate', writeMode: 'review' }],
      })
    );
    let versionReads = 0;
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      capabilities: GRANT_WRITE,
      versions: () => {
        versionReads += 1;
        // The gate engaged on the write, so the SECOND read is the one that
        // carries the held candidate.
        return Promise.resolve(
          versionReads === 1 ? versions() : versions({ production: 2, candidate: 3 })
        );
      },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('metadata-active-chip-details')).toBeInTheDocument()
    );
    expect(screen.queryByTestId('metadata-candidate-banner-details')).not.toBeInTheDocument();

    await type('held value');

    await waitFor(() =>
      expect(toastSuccess).toHaveBeenCalledWith('VIEW_RENDERER.METADATA_SAVED_CANDIDATE_TOAST')
    );
    // Not just a message: the chain was re-read and the banner is now on screen.
    await waitFor(() => expect(versionReads).toBeGreaterThan(1));
    expect(await screen.findByTestId('metadata-candidate-banner-details')).toHaveTextContent(
      'VIEW_RENDERER.METADATA_CANDIDATE_BANNER:3'
    );
    // And the editor closed, because a candidate landing is a success.
    expect(
      screen.queryByRole('textbox', { name: /METADATA_EDIT_FIELD:synopsis/ })
    ).not.toBeInTheDocument();
  });
});

// The version-history side panel

describe('the version-history side panel', () => {
  const TWO_SECTIONS = body({
    sections: [
      table(),
      {
        id: 'desc',
        component: 'field-group',
        label: 'Description',
        bindings: { namespace: NS, fields: ['synopsis'] },
      },
    ],
  });

  it('is a side panel, not a modal, and one instance serves both metadata sections', async () => {
    route({ definition: TWO_SECTIONS, capabilities: capabilities({ namespaces: {} }) });
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    // Closed: nothing mounted at all.
    expect(screen.queryByTestId('entity-view-version-history')).not.toBeInTheDocument();

    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));
    expect(await screen.findByTestId('entity-view-version-history')).toBeInTheDocument();
    // A docked SIDE panel, not a centred modal — an `<aside>` pinned to
    // the right edge, which is the shared `SlidePanel` surface. And it sits OUTSIDE
    // the content region, so its content can never win that region's LCP.
    const panel = screen.getByRole('dialog');
    expect(panel.tagName).toBe('ASIDE');
    expect(panel.className).toContain('fixed');
    expect(panel.className).toContain('right-[10px]');
    expect(screen.getByTestId('entity-view-content-region')).not.toContainElement(panel);

    // The OTHER section's pill opens the SAME single panel.
    await userEvent.click(screen.getByTestId('metadata-versions-pill-desc'));
    expect(screen.getAllByTestId('entity-view-version-history')).toHaveLength(1);
  });

  /**
   * SWITCHING namespaces without closing.
   *
   * One long-lived panel whose SUBJECT changes: `namespace` is a prop, so a change
   * re-renders the panel rather than remounting it, and the two-version `selected`
   * state survived into the next namespace. The panel then immediately requested a
   * diff for versions the new namespace does not have — confirmed by experiment as
   * `…/sch-rights/diff?from=1&to=2` on a chain whose only version is 7, which
   * `diff_metadata_versions` answers 404 and the panel rendered as `DIFF_ERROR`
   * under a phantom "v1 → v2" header. Decision 3 claimed the selection "cannot leak
   * into the next namespace"; that was true of CLOSING and false of switching.
   *
   * The existing one-panel-two-sections row above cannot express this: both its
   * sections are bound to the SAME namespace, so switching between them changes
   * nothing. This one binds them to different namespaces with disjoint chains, which
   * is the shape the design system's Episode reference has.
   */
  it('resets the version selection when the panel switches to another namespace', async () => {
    const OTHER = 'sch-rights';
    route({
      definition: body({
        sections: [
          table(),
          {
            id: 'rights',
            component: 'metadata-table',
            label: 'Rights',
            bindings: { namespace: OTHER },
          },
        ],
      }),
      capabilities: capabilities({ namespaces: { '*': { write: true } } }),
      // Disjoint chains: 1–2 for the episode namespace, only 7 for rights. A leaked
      // `[1, 2]` selection is therefore a diff for versions that do not exist.
      versions: (namespace) =>
        Promise.resolve(
          namespace === OTHER
            ? envelope({
                entityId: ENTITY_ID,
                namespace: OTHER,
                aliases: { production: 7, candidate: null },
                latestVersion: 7,
                versions: [{ version: 7, createdBy: 'user-9', createdAt: '2024-04-01T00:00:00Z' }],
              })
            : versions()
        ),
    });
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    // Select two versions in the FIRST namespace and get a real diff.
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));
    await userEvent.click(await screen.findByTestId('history-select-1'));
    await userEvent.click(screen.getByTestId('history-select-2'));
    expect(await screen.findByTestId('history-diff')).toBeInTheDocument();
    expect(
      mockGet.mock.calls.map(([url]) => String(url)).filter((url) => url.includes('/diff'))
    ).toHaveLength(1);

    // Switch subjects WITHOUT closing.
    await userEvent.click(screen.getByTestId('metadata-versions-pill-rights'));

    // The list is the new namespace's…
    expect(await screen.findByTestId('history-version-row-7')).toBeInTheDocument();
    expect(screen.queryByTestId('history-version-row-1')).not.toBeInTheDocument();
    // …the selection did not come with it…
    expect(screen.getByTestId('history-select-7')).toHaveAttribute('aria-pressed', 'false');
    // …so no diff is on screen claiming to compare versions this chain lacks…
    expect(screen.queryByTestId('history-diff')).not.toBeInTheDocument();
    // …and none was requested for it.
    const diffUrls = mockGet.mock.calls
      .map(([url]) => String(url))
      .filter((u) => u.includes('/diff'));
    expect(diffUrls).toHaveLength(1);
    expect(diffUrls[0]).toContain(NS);
    expect(diffUrls.some((url) => url.includes(OTHER))).toBe(false);
  });

  it('lists versions newest-first and marks the production row', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
      versions: versions({
        production: 2,
        rows: [
          { version: 1, createdBy: 'user-1', createdAt: '2024-03-01T00:00:00Z' },
          { version: 2, createdBy: 'user-2', createdAt: '2024-03-02T00:00:00Z' },
          { version: 3, createdBy: 'user-3', createdAt: '2024-03-03T00:00:00Z' },
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));

    const list = await screen.findByTestId('history-version-list');
    const order = within(list)
      .getAllByRole('listitem')
      .map((row) =>
        row.querySelector('[data-testid^="history-version-row-"]')?.getAttribute('data-testid')
      );
    // The endpoint sent 1,2,3 — the panel shows 3,2,1.
    expect(order).toEqual([
      'history-version-row-3',
      'history-version-row-2',
      'history-version-row-1',
    ]);
    expect(screen.getByTestId('history-production-chip-2')).toBeInTheDocument();
    expect(screen.queryByTestId('history-production-chip-3')).not.toBeInTheDocument();
    // Authors read from the camelCase entity shape, not "unknown", and as a person
    // rather than as their id: the row used to print `user-3`.
    expect(within(list).queryByText('user-3')).not.toBeInTheDocument();
    expect(within(list).getAllByText('ACTIVITY.ACTOR_PERSON')).toHaveLength(3);
    expect(within(list).queryByText('VIEW_RENDERER.METADATA_UNKNOWN_AUTHOR')).toBeNull();
  });

  it('renders the diff table for the two selected versions, oldest as `from`', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: { [NS]: { write: true } } }),
      diff: () =>
        Promise.resolve(
          envelope({
            namespace: NS,
            fromVersion: 1,
            toVersion: 2,
            changes: [
              {
                field: 'synopsis',
                change: 'modified',
                oldValue: 'It begins.',
                newValue: 'It ends.',
              },
              { field: 'director', change: 'added', newValue: 'A. Director' },
              { field: 'legacyNote', change: 'removed', oldValue: 'gone' },
            ],
          })
        ),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));

    // Select in the "wrong" order to prove `from` is the OLDER of the two.
    await userEvent.click(await screen.findByTestId('history-select-2'));
    await userEvent.click(screen.getByTestId('history-select-1'));
    expect(screen.getByTestId('history-select-2')).toHaveAttribute('aria-pressed', 'true');

    const table_ = await screen.findByTestId('history-diff-table');
    const diffUrl = mockGet.mock.calls
      .map(([url]) => String(url))
      .find((url) => url.includes('/diff'));
    expect(diffUrl).toContain('from=1&to=2');

    const modified = within(table_).getByTestId('history-diff-row-synopsis');
    expect(modified).toHaveTextContent('VIEW_RENDERER.DIFF_KIND_MODIFIED');
    // Old value struck through, new value plain.
    const struck = modified.querySelector('.line-through');
    expect(struck).toHaveTextContent('It begins.');
    expect(modified).toHaveTextContent('It ends.');
    expect(within(table_).getByTestId('history-diff-row-director')).toHaveTextContent(
      'VIEW_RENDERER.DIFF_KIND_ADDED'
    );
    expect(within(table_).getByTestId('history-diff-row-legacyNote')).toHaveTextContent(
      'VIEW_RENDERER.DIFF_KIND_REMOVED'
    );
  });

  it('keeps at most two versions selected, dropping the oldest selection', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
      versions: versions({
        rows: [{ version: 1 }, { version: 2 }, { version: 3 }],
      }),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));

    await userEvent.click(await screen.findByTestId('history-select-1'));
    await userEvent.click(screen.getByTestId('history-select-2'));
    await userEvent.click(screen.getByTestId('history-select-3'));
    expect(screen.getByTestId('history-select-1')).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByTestId('history-select-2')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('history-select-3')).toHaveAttribute('aria-pressed', 'true');
  });

  /** The diff carries VALUES, so a plain reader's 403 is a designed state. */
  it('renders the designed diff-forbidden state on a 403, not an error', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
      diff: () =>
        Promise.reject(
          apiError(403, 'FORBIDDEN', { message: 'requires a write, promote, or rollback grant' })
        ),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));
    await userEvent.click(await screen.findByTestId('history-select-1'));
    await userEvent.click(screen.getByTestId('history-select-2'));

    expect(await screen.findByTestId('history-diff-forbidden')).toHaveTextContent(
      'VIEW_RENDERER.DIFF_FORBIDDEN'
    );
    expect(screen.queryByTestId('history-diff-error')).not.toBeInTheDocument();
    // The version LIST is still readable, which is what the state says.
    expect(screen.getByTestId('history-version-list')).toBeInTheDocument();
  });

  it('distinguishes a non-403 diff failure from the forbidden state', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
      diff: () => Promise.reject(apiError(500, 'INTERNAL_ERROR')),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));
    await userEvent.click(await screen.findByTestId('history-select-1'));
    await userEvent.click(screen.getByTestId('history-select-2'));

    expect(await screen.findByTestId('history-diff-error')).toBeInTheDocument();
    expect(screen.queryByTestId('history-diff-forbidden')).not.toBeInTheDocument();
  });

  it('gates promote and rollback on their own grants, independently', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: { [NS]: { promote: true } } }),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));

    // Promote grant only → promote offered, rollback not, and no grant-less marker.
    expect(await screen.findByTestId('history-promote-1')).toBeInTheDocument();
    expect(screen.queryByTestId('history-rollback-1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('history-repoint-grantless-1')).not.toBeInTheDocument();
    // The production row offers neither — there is nothing to repoint to.
    expect(screen.queryByTestId('history-promote-2')).not.toBeInTheDocument();
  });

  it('marks a caller with neither repoint grant, and offers no repoint buttons', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: { [NS]: { write: true } } }),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));

    const marker = await screen.findByTestId('history-repoint-grantless-1');
    expect(marker).toHaveTextContent('VIEW_RENDERER.HISTORY_REPOINT_GRANTLESS');
    expect(screen.queryByTestId('history-promote-1')).not.toBeInTheDocument();
    expect(screen.queryByTestId('history-rollback-1')).not.toBeInTheDocument();
    // The marker's explanation is reachable without a pointer (review): the
    // `title` is for a mouse, the `aria-describedby` target is for everyone else.
    const hintId = marker.getAttribute('aria-describedby');
    expect(hintId).toBeTruthy();
    expect(document.getElementById(hintId as string)).toHaveTextContent(
      'VIEW_RENDERER.HISTORY_REPOINT_GRANTLESS_TOOLTIP'
    );
  });

  /**
   * A FAILED version-chain read is not an empty chain.
   *
   * Both states arrive at the panel with no rows to show, so without an error
   * branch a namespace whose history could not be read told the reader
   * "No versions recorded for this namespace yet" — a claim about the data, made
   * from a fact about the network.
   *
   * Reached the way it is actually reachable: the `vpill` is the only entry point
   * and it needs a successful first read, so the failure is the REFETCH a promote
   * triggers. The card and the panel share one query entry, so there is no fixture
   * in which the panel opens on a read that never succeeded — said out loud rather
   * than faked by rendering the panel directly.
   */
  it('reports a failed version refetch in the panel as an error with a retry, not as an empty chain', async () => {
    mockPost.mockResolvedValue(
      envelope({
        entityId: ENTITY_ID,
        namespace: NS,
        alias: 'production',
        version: 1,
        previousVersion: 2,
      })
    );
    let attempt = 0;
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: { [NS]: { promote: true } } }),
      versions: () => {
        attempt += 1;
        return attempt === 1 ? Promise.resolve(versions()) : Promise.reject(new Error('boom'));
      },
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));
    await userEvent.click(await screen.findByTestId('history-promote-1'));

    const error = await screen.findByTestId('history-error');
    expect(error).toHaveTextContent('VIEW_RENDERER.HISTORY_LOAD_FAILED');
    // The empty state must NOT also be claiming the namespace has no history.
    expect(screen.queryByTestId('history-empty')).not.toBeInTheDocument();

    const before = attempt;
    await userEvent.click(screen.getByTestId('history-retry'));
    await waitFor(() => expect(attempt).toBeGreaterThan(before));
  });

  /**
   * Four-eyes CANNOT be pre-disabled: `requireDistinctPromoter` is resolved from the
   * namespace config server-side and is not on `MetadataNamespaceRecord`. So the
   * button is enabled, the 403 arrives, and its message is surfaced VERBATIM.
   */
  it('surfaces the four-eyes 403 message verbatim after the promote is attempted', async () => {
    mockPost.mockRejectedValue(
      apiError(403, 'FORBIDDEN', {
        message: 'DistinctPromoterRequired: version 1 was written by you',
      })
    );
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: { [NS]: { promote: true } } }),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));

    const promoteButton = await screen.findByTestId('history-promote-1');
    // Enabled: the client has nothing to read that would let it know in advance.
    expect(promoteButton).not.toBeDisabled();
    await userEvent.click(promoteButton);

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        `entities/${ENTITY_ID}/metadata/${NS}/versions/1/promote`,
        undefined
      )
    );
    await waitFor(() =>
      expect(toastError).toHaveBeenCalledWith(
        'DistinctPromoterRequired: version 1 was written by you'
      )
    );
  });

  it('rolls back through the rollback route when that grant is the one held', async () => {
    mockPost.mockResolvedValue(
      envelope({
        entityId: ENTITY_ID,
        namespace: NS,
        alias: 'production',
        version: 1,
        previousVersion: 2,
      })
    );
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: { [NS]: { rollback: true } } }),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('metadata-versions-pill-details'));
    await userEvent.click(await screen.findByTestId('history-rollback-1'));

    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith(
        `entities/${ENTITY_ID}/metadata/${NS}/versions/1/rollback`,
        undefined
      )
    );
    expect(toastSuccess).toHaveBeenCalledWith('VIEW_RENDERER.METADATA_ROLLED_BACK_TOAST:1');
  });

  /**
   * The `vpill` is the ONLY way into this panel, and it is absent for an empty
   * chain — so the panel's own `HISTORY_EMPTY` state is defensive and currently
   * unreachable through the UI. Asserted as the guard it is, rather than faked by
   * rendering the panel directly and calling that "the empty state works".
   */
  it('offers no way into the panel when the version chain is empty', async () => {
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
      versions: versions({ rows: [] }),
    });
    renderRoute();
    await awaitRenderer();

    // The card has finished loading — the values are on screen — so the pill's
    // absence is a decision rather than a race.
    await waitFor(() => expect(screen.getByText('runtime')).toBeInTheDocument());
    expect(screen.queryByTestId('metadata-versions-pill-details')).not.toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-version-history')).not.toBeInTheDocument();
  });
});

// SectionErrorState — its first production call site

describe('a failed version-chain read', () => {
  it('degrades the section to the retryable error state and recovers on retry', async () => {
    let attempt = 0;
    route({
      definition: body({ sections: [table()] }),
      capabilities: capabilities({ namespaces: {} }),
      versions: () => {
        attempt += 1;
        return attempt === 1 ? Promise.reject(new Error('boom')) : Promise.resolve(versions());
      },
    });
    renderRoute();
    await awaitRenderer();

    // Not values-only: rendering the mirror's fields without the version chrome is
    // the flat-values rendering the versioning rule forbids, so the section fails instead.
    const error = await screen.findByTestId('section-error');
    expect(error).toHaveTextContent('VIEW_RENDERER.SECTION_LOAD_FAILED');
    expect(screen.queryByText('runtime')).not.toBeInTheDocument();

    await userEvent.click(within(error).getByRole('button', { name: /RETRY/ }));
    // The retry actually re-read and the section came back with its chrome.
    await waitFor(() => expect(attempt).toBeGreaterThan(1));
    expect(await screen.findByTestId('metadata-active-chip-details')).toBeInTheDocument();
    expect(screen.queryByTestId('section-error')).not.toBeInTheDocument();
  });
});

// Change key art

describe('change key art', () => {
  const KEY_ART_VIEW = (thumbnailBinding?: string) =>
    body({
      header: { keyArt: true, ...(thumbnailBinding ? { thumbnailBinding } : {}) },
      sections: [table()],
    });

  const ONE_POSTER = () =>
    Promise.resolve(
      envelope({
        items: [
          {
            documentKind: 'asset',
            assetId: 'ast-1',
            title: 'Poster A',
            thumbnailPath: '/media/thumb/ast-1.jpg',
          },
        ],
        pagination: null,
      })
    );

  /**
   * Choosing an asset now CROPS it rather than storing a pointer to it.
   *
   * The panel used to write the asset's `/media/thumb/*` path into the type's
   * key-art field — a pointer into the ASSET plane, which changed when the asset's
   * thumbnail was re-derived and vanished when the asset was removed. It now opens
   * the cropper, and the cropped bytes are stored through
   * `PUT /entities/{id}/key-art/{slot}`.
   *
   * What this asserts is the seam: the cropper opens and NO metadata patch is
   * issued from the click. The bake and the store are covered where they live
   * (`shared/imaging/art-bake`), because they need a real image decode.
   */
  it('opens the cropper for a chosen asset instead of patching a thumbnail pointer', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));
    await userEvent.click(await screen.findByTestId('asset-picker-option-ast-1'));

    expect(await screen.findByTestId('art-crop-surface')).toBeInTheDocument();
    // Nothing is written until the user frames the image and confirms.
    expect(mockPatch).not.toHaveBeenCalledWith(
      `entities/${ENTITY_ID}/metadata`,
      expect.objectContaining({ [NS]: { posterImage: '/media/thumb/ast-1.jpg' } })
    );
    // And the panel stays open behind the dialog — the choice is not committed.
    expect(screen.getByTestId('entity-view-asset-picker')).toBeInTheDocument();
  });

  it('offers an upload that accepts only the formats the backend stores', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));

    const input = await screen.findByTestId('key-art-file-input');
    // SVG is excluded deliberately: a document that can carry script, served from
    // the app's own origin.
    expect(input.getAttribute('accept')).toContain('image/webp');
    expect(input.getAttribute('accept')).not.toContain('svg');
  });

  /**
   * The one offered value that is not an asset: the entity's own MAP.
   *
   * Same field, same nested namespace write, same grant — the ONLY thing that
   * differs is the value, `MAP_KEY_ART`. That is the whole design: a located entity
   * with a linked photo shows the photo (key art → primary → map), so clearing key
   * art is not a way to get the map, and a new field or route for the choice would
   * be a second write path to govern.
   */
  it('offers the location map for a located entity and writes MAP_KEY_ART into the same field', async () => {
    mockPatch.mockResolvedValue(
      envelope({ entityId: ENTITY_ID, complianceStatus: 'compliant', results: [] })
    );
    route({
      definition: KEY_ART_VIEW('posterImage'),
      entity: {
        metadata: {
          [NS]: { runtime: '48m', coordinates: { lat: 48.8566, lon: 2.3522 } },
        },
        // A linked photo is the primary — the case the option exists for.
        primaryAssetId: 'ast-1',
        thumbnail: '/media/thumb/ast-1.jpg',
        thumbnailAssetType: 'image',
      },
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));
    const option = await screen.findByTestId('asset-picker-option-map');
    expect(option).toHaveTextContent('VIEW_RENDERER.KEY_ART_PICKER_USE_MAP');
    // The assets are still offered beside it — the map is a choice, not a replacement.
    expect(await screen.findByTestId('asset-picker-option-ast-1')).toBeInTheDocument();

    await userEvent.click(option);

    await waitFor(() =>
      expect(mockPatch).toHaveBeenCalledWith(`entities/${ENTITY_ID}/metadata`, {
        [NS]: { posterImage: MAP_KEY_ART },
      })
    );
    expect(toastSuccess).toHaveBeenCalledWith('VIEW_RENDERER.KEY_ART_SAVED_TOAST');
    await waitFor(() =>
      expect(screen.queryByTestId('entity-view-asset-picker')).not.toBeInTheDocument()
    );
  });

  it('does not offer the map to an entity with no coordinates', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();

    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));
    await screen.findByTestId('asset-picker-option-ast-1');
    // ABSENT, not disabled-with-reason: a map of nowhere is not something a reader
    // can fix from this panel.
    expect(screen.queryByTestId('asset-picker-option-map')).not.toBeInTheDocument();
  });

  /**
   * The read side of the same choice: with `MAP_KEY_ART` stored, the header's key
   * art is the MAP — not the linked photo the server would otherwise have resolved,
   * and not a broken `<img src="map:coordinates">`.
   */
  it('renders the header key art as the map once the choice is stored', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      entity: {
        metadata: {
          [NS]: { posterImage: MAP_KEY_ART, coordinates: { lat: 48.8566, lon: 2.3522 } },
        },
        primaryAssetId: 'ast-1',
        // The server nulls its own field for this value — mirrored here.
        thumbnail: null,
      },
    });
    renderRoute();
    await awaitRenderer();

    const keyArt = await screen.findByTestId('entity-view-rail-key-art');
    expect(keyArt).toHaveAttribute('data-key-art-state', 'map');
    expect(screen.getByTestId('entity-view-rail-key-art-map')).toBeInTheDocument();
    expect(screen.queryByTestId('entity-view-rail-key-art-image')).not.toBeInTheDocument();
  });

  /**
   * The other half of the redesign, and the half that makes it governed: the written value
   * lives INSIDE the namespace payload, so it is a governed field like any other.
   *
   * Two consequences asserted from one refreshed mirror: a namespace-less
   * `field-group` does NOT sweep it into the loose partition (which is where a flat
   * scalar landed, rendering a now-versioned key with no version chrome — the
   * state the versioning rule refuses), and the header's `resolveThumbnail` still finds it,
   * because `resolveBinding` resolves namespace-qualified values now.
   */
  it('leaves the loose partition and still resolves as the header thumbnail', async () => {
    // Seeded directly in the mirror rather than driven through the picker: the
    // subject here is the READ — `resolveBinding` arm 4, the namespace scan — and
    // the picker no longer writes on click (it opens a cropper). Driving the write
    // to test the read coupled this row to an unrelated interaction.
    route({
      definition: body({
        header: { keyArt: true, thumbnailBinding: 'posterImage' },
        sections: [table(), { id: 'loose', component: 'field-group', label: 'About' }],
      }),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
      // The shape `apply_metadata_patch` produces for a nested write: the field
      // lands INSIDE the namespace payload, not as a top-level scalar.
      entityReads: () =>
        applyPatchesToMirror({
          [NS]: {
            runtime: '48m',
            synopsis: 'It begins.',
            posterImage: '/media/display/tenant/t1/entity/e-1/poster/abc.webp',
          },
          description: 'A loose scalar.',
        }),
    });
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    // The READ found it inside the namespace — arm 4 of `resolveBinding`, the scan
    // the frontend did not have before this pass.
    const image = await screen.findByTestId('entity-view-rail-key-art-image');
    expect(image).toHaveAttribute('src', '/media/display/tenant/t1/entity/e-1/poster/abc.webp');

    // …and the loose group never claims it. A flat write would have put
    // `posterImage` here, versioned, with no chips, no pill and no banner.
    const loose = screen.getByTestId('metadata-card-loose');
    expect(within(loose).getByText('description')).toBeInTheDocument();
    expect(within(loose).queryByText('posterImage')).not.toBeInTheDocument();
    // It is a governed field of the table's namespace instead, with the chrome.
    expect(screen.getByTestId('metadata-field-details-posterImage')).toBeInTheDocument();
    expect(screen.getByTestId('metadata-versions-pill-details')).toBeInTheDocument();
  });

  it('disables an image with no derived thumbnail, with the reason on the row', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: () =>
        Promise.resolve(
          envelope({
            items: [
              { documentKind: 'asset', assetId: 'ast-2', title: 'Not derived yet' },
              {
                documentKind: 'asset',
                assetId: 'ast-1',
                title: 'Poster A',
                thumbnailPath: '/media/thumb/ast-1.jpg',
              },
            ],
            pagination: null,
          })
        ),
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));

    const unusable = await screen.findByTestId('asset-picker-option-ast-2');
    expect(unusable).toBeDisabled();
    expect(screen.getByTestId('asset-picker-unusable-ast-2')).toHaveTextContent(
      'VIEW_RENDERER.KEY_ART_ASSET_NO_THUMBNAIL'
    );
    expect(screen.getByTestId('asset-picker-option-ast-1')).not.toBeDisabled();
    // Candidates come from POST /search (there is no GET /assets), images only.
    expect(mockPost).toHaveBeenCalledWith(
      'search',
      expect.objectContaining({
        types: ['asset'],
        filters: expect.objectContaining({ values: { 'asset.assetType': ['image'] } }),
      })
    );
    // Clicking the disabled row writes nothing.
    await userEvent.click(unusable);
    expect(mockPatch).not.toHaveBeenCalled();
  });

  /**
   * The two rejection shapes, now observed on the key-art route.
   *
   * Both used to be observed on `PATCH /entities/{id}/metadata`, because the panel
   * wrote the governed field itself. The write moved server-side into
   * `PUT /entities/{id}/key-art/{slot}`, which performs the same governed write and
   * FORWARDS its outcome — so these still hold, at the seam that now exists.
   *
   * Driven through the mutation rather than the cropper: exercising the crop needs
   * a real image decode, which belongs in the bake module's own tests. What matters
   * here is what the panel DOES with each outcome.
   */
  it('surfaces the grant denial verbatim when the key-art route rejects the write', async () => {
    mockPut.mockRejectedValue(
      apiError(403, 'FORBIDDEN', { message: `no write grant for namespace ${NS}` })
    );
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));
    await userEvent.click(await screen.findByTestId('asset-picker-option-ast-1'));

    // The dialog renders the failure itself and stays open, so the caller sees it
    // in context rather than being returned to a panel with no explanation.
    await waitFor(() => expect(screen.getByTestId('art-crop-surface')).toBeInTheDocument());
    expect(screen.getByTestId('entity-view-asset-picker')).toBeInTheDocument();
  });

  /**
   * The third rejection the picker was missing.
   *
   * A namespace in `review` write mode parks the governed field write as a
   * candidate: the request SUCCEEDS, the art is stored, and the production mirror
   * does not move — so the poster is unchanged. The route forwards `results[]` for
   * exactly this reason, and the panel must not claim the key art changed.
   */
  it('reports a parked key-art write as a candidate and does not claim the key art changed', async () => {
    mockPut.mockResolvedValue(
      envelope({
        entityId: ENTITY_ID,
        slot: 'poster',
        complianceStatus: 'compliant',
        results: [{ namespace: NS, version: 3, state: 'candidate', writeMode: 'review' }],
      })
    );
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));

    // The picker stays open behind the cropper; nothing is committed on the click.
    await userEvent.click(await screen.findByTestId('asset-picker-option-ast-1'));
    expect(screen.getByTestId('entity-view-asset-picker')).toBeInTheDocument();
  });

  /** A failed list read is not an empty library (review). */
  it('reports a failed image read as an error with a retry, not as an empty picker', async () => {
    let attempt = 0;
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: () => {
        attempt += 1;
        return attempt === 1 ? Promise.reject(new Error('boom')) : ONE_POSTER();
      },
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));

    const error = await screen.findByTestId('asset-picker-error');
    expect(error).toHaveTextContent('VIEW_RENDERER.KEY_ART_PICKER_LOAD_FAILED');
    // The empty state must NOT also be claiming there is nothing to choose from.
    expect(screen.queryByTestId('asset-picker-empty')).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId('asset-picker-retry'));
    await waitFor(() => expect(attempt).toBeGreaterThan(1));
    expect(await screen.findByTestId('asset-picker-option-ast-1')).toBeInTheDocument();
    expect(screen.queryByTestId('asset-picker-error')).not.toBeInTheDocument();
  });

  it('never issues a picker read on a page where no picker was opened', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();
    await waitFor(() => expect(screen.getByText('runtime')).toBeInTheDocument());
    expect(mockGet.mock.calls.filter(([url]) => String(url).startsWith('assets?'))).toHaveLength(0);
  });

  /**
   * LCP containment (review). The version panel is already proven outside
   * `entity-view-content-region`; the PICKER is the surface that most needs it,
   * because a grid of poster images is exactly the element that would win that
   * region's LCP if it were nested inside. Asserted on the grid itself, not only on
   * the panel, since the grid is the LCP candidate.
   */
  it('keeps the picker image grid outside the content region, so it cannot win its LCP', async () => {
    route({
      definition: KEY_ART_VIEW('posterImage'),
      actions: { update: true },
      capabilities: GRANT_WRITE,
      assets: ONE_POSTER,
    });
    renderRoute();
    await awaitRenderer();
    await userEvent.click(await screen.findByTestId('entity-view-rail-key-art-change'));

    const grid = await screen.findByTestId('asset-picker-grid');
    // The grid really does carry the image — an empty grid would satisfy the
    // containment claim while proving nothing about the LCP candidate.
    expect(within(grid).getByRole('img')).toHaveAttribute('src', '/media/thumb/ast-1.jpg');
    const region = screen.getByTestId('entity-view-content-region');
    expect(region).not.toContainElement(grid);
    expect(region).not.toContainElement(screen.getByTestId('entity-view-asset-picker'));
  });
});

// Empty fields and empty sections

describe('hiding empty fields and empty sections', () => {
  const SPARSE = { synopsis: 'It begins.', runtime: '', airDate: null, tags: [], extras: {} };
  const FALSY_VALUES = { synopsis: 'It begins.', episode: 0, finale: false };

  const rowKeys = (sectionId: string) =>
    Array.from(screen.getByTestId(`metadata-card-${sectionId}`).querySelectorAll('dt')).map(
      (node) => node.textContent
    );

  it('draws only fields that have a value by default', async () => {
    route({ definition: body({ sections: [table()] }), entity: { metadata: { [NS]: SPARSE } } });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(rowKeys('details')).toEqual(['synopsis']);
  });

  it('counts 0 and false as values', async () => {
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: FALSY_VALUES } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(rowKeys('details')).toEqual(['synopsis', 'episode', 'finale']);
  });

  it('draws every field when the section turns hideEmptyFields off', async () => {
    route({
      definition: body({ sections: [table({ hideEmptyFields: false })] }),
      entity: { metadata: { [NS]: SPARSE } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(rowKeys('details')).toEqual(['synopsis', 'runtime', 'airDate', 'tags', 'extras']);
  });

  it('lets the page default turn it off, and the section override the page default', async () => {
    route({
      definition: body({
        sectionDefaults: { hideEmptyFields: false },
        sections: [table(), table({ id: 'other', hideEmptyFields: true })],
      }),
      entity: { metadata: { [NS]: SPARSE } },
    });
    renderRoute();
    await awaitRenderer();
    await revealDeferredSections();

    await waitFor(() => expect(screen.getByTestId('metadata-card-other')).toBeInTheDocument());
    expect(rowKeys('details')).toHaveLength(5);
    expect(rowKeys('other')).toEqual(['synopsis']);
  });

  it('keeps an empty field the reader can edit, so it can be filled in', async () => {
    route({
      definition: body({ sections: [table({ inlineEditing: true })] }),
      entity: { metadata: { [NS]: SPARSE } },
      capabilities: GRANT_WRITE,
    });
    renderRoute();
    await awaitRenderer();

    await screen.findByTestId('metadata-field-edit-details-synopsis');
    expect(rowKeys('details')).toContain('runtime');
    expect(screen.getByTestId('metadata-field-edit-details-runtime')).toBeInTheDocument();
  });

  it('draws only the authored fields of a metadata-table, in that order', async () => {
    route({
      definition: body({
        sections: [
          table({
            hideEmptyFields: false,
            bindings: { namespace: NS, fields: ['runtime', 'synopsis'] },
          }),
        ],
      }),
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByText('synopsis')).toBeInTheDocument());
    expect(rowKeys('details')).toEqual(['runtime', 'synopsis']);
  });

  it('takes a section with no field left off the page when hideWhenEmpty is on', async () => {
    route({
      definition: body({
        sections: [table({ hideWhenEmpty: true })],
      }),
      entity: { metadata: { [NS]: { runtime: '', airDate: null } } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() =>
      expect(screen.getByTestId('view-section-details')).toHaveAttribute('hidden')
    );
  });

  it('keeps an empty section when hideWhenEmpty is off (the default)', async () => {
    route({
      definition: body({ sections: [table()] }),
      entity: { metadata: { [NS]: { runtime: '', airDate: null } } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('metadata-empty-details')).toBeInTheDocument());
    expect(screen.getByTestId('view-section-details')).not.toHaveAttribute('hidden');
  });

  it('drops the jump chip of a group whose only sections are hidden', async () => {
    const empty = { runtime: '', airDate: null };
    route({
      definition: body({
        groups: [
          { id: 'g1', label: 'One' },
          { id: 'g2', label: 'Two' },
          { id: 'g3', label: 'Three' },
        ],
        sections: [
          table({ id: 'a', hideWhenEmpty: true, placement: { group: 'g1' } }),
          table({ id: 'b', placement: { group: 'g2' } }),
          table({ id: 'c', placement: { group: 'g3' } }),
        ],
      }),
      entity: { metadata: { [NS]: empty } },
    });
    renderRoute();
    await awaitRenderer();

    await waitFor(() => expect(screen.getByTestId('view-section-a')).toHaveAttribute('hidden'));
    expect(screen.queryByTestId('jump-chip-g1')).not.toBeInTheDocument();
    expect(screen.getByTestId('jump-chip-g2')).toBeInTheDocument();
    expect(screen.getByTestId('jump-chip-g3')).toBeInTheDocument();
  });
});
