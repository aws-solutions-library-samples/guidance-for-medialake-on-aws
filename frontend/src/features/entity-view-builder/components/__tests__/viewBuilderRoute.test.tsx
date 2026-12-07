/**
 * The builder shell: the gate, the writes, and the refusals.
 *
 * These rows are about WIRING, which is the half the pure model cannot prove: that the
 * permission gate produces a refusal, that a 403 on a write
 * says the work is preserved, and that a 422's findings reach the editor bar and the
 * canvas rather than being logged.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockPost = vi.fn();
const mockPut = vi.fn();
const mockToast = vi.fn();
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));
const permissions = vi.hoisted(() => ({
  canCreate: true,
  canRead: true,
  canUpdate: true,
  canPublish: true,
  canDelete: true,
  canAuthor: true,
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (url: string) => mockGet(url),
      post: (url: string, body?: unknown) => mockPost(url, body),
      put: (url: string, body?: unknown) => mockPut(url, body),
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
// Only the ONE hook is replaced: mocking the module wholesale removed `usePermission`,
// which `MetadataCard` calls, and every metadata section on the canvas silently fell into
// its error boundary — a canvas rendering fallbacks would have passed these rows while
// proving nothing about the canvas.
vi.mock('@/authorization/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/authorization/hooks')>();
  return { ...actual, useEntityViewPermissions: () => permissions };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return { ...actual, toast: (...args: unknown[]) => mockToast(...args) };
});

import { ApiError } from '@/shared/api';
import { ViewBuilderRoute } from '../ViewBuilderRoute';
import { resetBuilderStore } from '../../store';

/**
 * An `ApiError` built the way the client builds one — from the WIRE envelope.
 *
 * Its constructor takes `{status, error: {...}}`, not flat fields; hand-rolling the flat
 * shape throws inside the constructor, which is how this helper came to exist.
 */
function apiError(status: number, code: string, details?: Record<string, unknown>): ApiError {
  return new ApiError({
    status,
    error: { code, message: code, correlationId: 'test', timestamp: 'now', details },
  } as never);
}

const DRAFT = {
  entityTypeId: 'person',
  scope: 'tenant',
  status: 'draft',
  schemaVersion: '1',
  revision: 3,
  nextVersion: 4,
  definition: {
    schemaVersion: '1',
    entityTypeId: 'person',
    header: { titleBinding: 'name' },
    sections: [
      { id: 'bio', component: 'field-group' },
      { id: 'graph', component: 'graph-launcher' },
    ],
  },
};

function renderBuilder() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ViewBuilderRoute entityTypeId="person" onExit={vi.fn()} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  resetBuilderStore();
  mockGet.mockReset();
  mockPost.mockReset();
  mockPut.mockReset();
  mockToast.mockReset();
  permissions.canAuthor = true;
  permissions.canPublish = true;
  mockGet.mockImplementation((url: string) => {
    if (String(url).startsWith('entity-views/person')) {
      return Promise.resolve({ data: { draft: DRAFT, active: null } });
    }
    return Promise.resolve({ data: {} });
  });
});

describe('the gate is permission, with a refusal for a missing grant', () => {
  it('refuses a reader with PERMISSION copy', () => {
    permissions.canAuthor = false;
    renderBuilder();
    expect(screen.getByTestId('builder-refusal')).toHaveTextContent(
      'VIEW_BUILDER.GATE.FORBIDDEN_TITLE'
    );
  });

  it('opens for an author who holds the grant', async () => {
    renderBuilder();
    expect(await screen.findByTestId('builder-shell')).toBeInTheDocument();
  });
});

describe('the draft round trip', () => {
  it('loads the draft and shows its next version', async () => {
    renderBuilder();
    expect(await screen.findByTestId('builder-draft-pill')).toHaveTextContent(
      'VIEW_BUILDER.BAR.DRAFT_VERSION:4'
    );
  });

  it('save is disabled until something changes, then sends the occ revision', async () => {
    const user = userEvent.setup();
    renderBuilder();
    const save = await screen.findByTestId('builder-save');
    expect(save).toBeDisabled();

    // Hide a section: an edit the canvas offers and the definition records.
    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-visibility-bio'));
    await waitFor(() => expect(screen.getByTestId('builder-save')).toBeEnabled());

    mockPut.mockResolvedValue({ data: { ...DRAFT, revision: 4 } });
    await user.click(screen.getByTestId('builder-save'));

    await waitFor(() => expect(mockPut).toHaveBeenCalledTimes(1));
    const [url, payload] = mockPut.mock.calls[0];
    expect(url).toBe('entity-views/person/draft');
    // `revision`, not `version`: the occ token the editor READ.
    expect(payload).toMatchObject({ revision: 3 });
    expect(payload.definition.sections[0]).toMatchObject({ id: 'bio', visible: false });
  });

  it('a clean save clears the chip to CLEAN, not to silence', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');
    expect(screen.getByTestId('builder-validation')).toHaveAttribute(
      'data-validation-state',
      'unvalidated'
    );

    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-visibility-bio'));
    mockPut.mockResolvedValue({ data: { ...DRAFT, revision: 4 } });
    await user.click(screen.getByTestId('builder-save'));

    await waitFor(() =>
      expect(screen.getByTestId('builder-validation')).toHaveAttribute(
        'data-validation-state',
        'clean'
      )
    );
  });
});

describe('a refused write', () => {
  async function editAndSave(user: ReturnType<typeof userEvent.setup>) {
    await screen.findByTestId('builder-shell');
    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-visibility-bio'));
    await user.click(screen.getByTestId('builder-save'));
  }

  it('surfaces a 422 envelope on the chip AND on the offending section', async () => {
    const user = userEvent.setup();
    mockPut.mockRejectedValue(
      apiError(422, 'ENTITYVIEW-010', {
        errors: [
          {
            code: 'ENTITYVIEW-012',
            field: 'sections.1.relationshipProfile',
            rule: 'inert-configuration',
            message: 'inert',
            severity: 'blocking',
          },
        ],
        warnings: [],
        fieldSetResolved: true,
      })
    );
    renderBuilder();
    await editAndSave(user);

    await waitFor(() =>
      expect(screen.getByTestId('builder-validation')).toHaveAttribute(
        'data-validation-state',
        'blocking'
      )
    );
    // The same finding, in both places. Index 1 is `graph`.
    expect(screen.getByTestId('canvas-section-error-graph')).toBeInTheDocument();
  });

  it('distinguishes UNCHECKED from clean when the field set did not resolve', async () => {
    // "0 issues" would be a claim the server never made.
    const user = userEvent.setup();
    mockPut.mockRejectedValue(
      apiError(422, 'ENTITYVIEW-010', { errors: [], warnings: [], fieldSetResolved: false })
    );
    renderBuilder();
    await editAndSave(user);
    await waitFor(() =>
      expect(screen.getByTestId('builder-validation')).toHaveAttribute(
        'data-validation-state',
        'unchecked'
      )
    );
  });

  it('shows the work-preserving banner for ANY 403, not only ENTITYVIEW-009', async () => {
    // Deploying this found that the EDGE denies first with a generic
    // `{"code": "FORBIDDEN"}`, so keying on the domain code would leave the majority
    // path silent.
    const user = userEvent.setup();
    mockPut.mockRejectedValue(apiError(403, 'FORBIDDEN'));
    renderBuilder();
    await editAndSave(user);

    const banner = await screen.findByTestId('builder-forbidden-banner');
    expect(banner).toHaveAttribute('role', 'alert');
    expect(banner).toHaveTextContent('VIEW_BUILDER.GATE.WRITE_FORBIDDEN');
  });

  it('keeps the edit after a refusal — the draft is still dirty', async () => {
    const user = userEvent.setup();
    mockPut.mockRejectedValue(apiError(403, 'FORBIDDEN'));
    renderBuilder();
    await editAndSave(user);
    await screen.findByTestId('builder-forbidden-banner');
    // Still offering the save: the work was not discarded, which is what the banner says.
    expect(screen.getByTestId('builder-save')).toBeEnabled();
  });
});

describe('deleting a section', () => {
  it('takes two presses and offers an undo that restores it', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-delete-bio'));
    // Still there: the first press only arms.
    expect(screen.getByTestId('canvas-section-bio')).toBeInTheDocument();

    await user.click(screen.getByTestId('canvas-section-confirm-delete-bio'));
    await waitFor(() => expect(screen.queryByTestId('canvas-section-bio')).toBeNull());

    // The toast carries the undo action, which puts the section back where it was.
    expect(mockToast).toHaveBeenCalledTimes(1);
    const [, options] = mockToast.mock.calls[0];
    expect(options.action.label).toBe('VIEW_BUILDER.TOAST.UNDO');
    options.action.onClick();
    await waitFor(() => expect(screen.getByTestId('canvas-section-bio')).toBeInTheDocument());
    expect(screen.getByTestId('canvas-section-bio')).toHaveAttribute('data-section-index', '0');
  });

  it('uses no modal', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');
    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-delete-bio'));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('the undo KEEPS work done after the delete', async () => {
    /*
      The toast outlives the gesture by seconds, and an author keeps working. Restoring
      into the body captured at delete time silently discarded every section added in the
      meantime — a data-loss bug that the immediate-undo row above could never see,
      because it clicked with nothing in between.
    */
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-delete-bio'));
    await user.click(screen.getByTestId('canvas-section-confirm-delete-bio'));
    await waitFor(() => expect(screen.queryByTestId('canvas-section-bio')).toBeNull());

    // Work done while the toast is up.
    await user.click(screen.getByTestId('library-item-map'));
    await screen.findByTestId('canvas-section-map');

    const [, options] = mockToast.mock.calls[0];
    options.action.onClick();

    await waitFor(() => expect(screen.getByTestId('canvas-section-bio')).toBeInTheDocument());
    // BOTH: the restored section AND the one added after the delete.
    expect(screen.getByTestId('canvas-section-map')).toBeInTheDocument();
  });

  it('arming the confirm moves focus onto it, so Escape can reach it', async () => {
    // Arming REPLACES the button that had focus. Without the move, focus falls to
    // `<body>`: the confirm is unreachable and the Escape handler never fires.
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');
    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-delete-bio'));

    const confirm = screen.getByTestId('canvas-section-confirm-delete-bio');
    await waitFor(() => expect(confirm).toHaveFocus());

    await user.keyboard('{Escape}');
    await waitFor(() =>
      expect(screen.queryByTestId('canvas-section-confirm-delete-bio')).toBeNull()
    );
    // And the section is still there: Escape disarms, it does not delete.
    expect(screen.getByTestId('canvas-section-bio')).toBeInTheDocument();
  });
});

describe('a failed READ is not a missing view', () => {
  it('treats a 404 as NOTHING TO EDIT, not as a failure', async () => {
    /*
      `ENTITYVIEW-006` is the server saying there is no view in this partition. Every
      shipped `person` view is platform-scoped, so the tenant read 404s on a perfectly
      healthy environment — which is how the first version of this branch came to report a
      normal state as a read failure, with a retry button that could only 404 again.
    */
    mockGet.mockImplementation((url: string) => {
      if (String(url).startsWith('entity-views/person')) {
        return Promise.reject(apiError(404, 'ENTITYVIEW-006'));
      }
      return Promise.resolve({ data: {} });
    });
    renderBuilder();
    const refusal = await screen.findByTestId('builder-refusal');
    expect(refusal).toHaveTextContent('VIEW_BUILDER.GATE.NO_VIEW_TITLE');
    expect(refusal).not.toHaveTextContent('VIEW_BUILDER.GATE.LOAD_FAILED_TITLE');
    expect(screen.queryByTestId('builder-retry')).toBeNull();
  });

  it('says the load failed, and offers a retry', async () => {
    /*
      The draft query does not retry, so a 500 leaves `data` undefined. Reporting that as
      "this entity type has no view yet" tells an author their work is gone when it is
      merely unreachable.
    */
    mockGet.mockImplementation((url: string) => {
      if (String(url).startsWith('entity-views/person')) {
        return Promise.reject(apiError(500, 'INTERNAL'));
      }
      return Promise.resolve({ data: {} });
    });
    renderBuilder();
    const refusal = await screen.findByTestId('builder-refusal');
    expect(refusal).toHaveTextContent('VIEW_BUILDER.GATE.LOAD_FAILED_TITLE');
    expect(refusal).not.toHaveTextContent('VIEW_BUILDER.GATE.NO_VIEW_TITLE');
    expect(screen.getByTestId('builder-retry')).toBeInTheDocument();
  });
});

describe('the library adds sections', () => {
  it('adds at the end and selects what it added', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('library-item-map'));
    const added = await screen.findByTestId('canvas-section-map');
    expect(added).toHaveAttribute('data-selected', 'true');
    expect(screen.getByTestId('inspector-subject')).toHaveTextContent(
      'VIEW_BUILDER.INSPECTOR.SUBJECT_SECTION'
    );
  });

  it('the budget readout counts the visible sections, header excluded', async () => {
    renderBuilder();
    await screen.findByTestId('builder-shell');
    // Two sections in the fixture; the header is not one of them.
    expect(screen.getByTestId('budget-indicator')).toHaveTextContent(
      'VIEW_BUILDER.BUDGET.SECTIONS:2,20'
    );
    expect(screen.getByTestId('budget-indicator')).toHaveAttribute('data-budget-tier', 'ok');
  });
});

describe('publish', () => {
  it('is held while the draft is dirty, because publish reads the SAVED draft', async () => {
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');
    expect(screen.getByTestId('builder-publish')).toBeEnabled();

    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('canvas-section-visibility-bio'));
    await waitFor(() => expect(screen.getByTestId('builder-publish')).toBeDisabled());
  });

  it('surfaces the publish gate’s own findings', async () => {
    // The publish-only rules (budget, no content section, title binding) do not fire on
    // save, so this is the only place an author learns them.
    const user = userEvent.setup();
    mockPost.mockRejectedValue(
      apiError(422, 'ENTITYVIEW-010', {
        errors: [
          {
            code: 'ENTITYVIEW-025',
            field: 'sections',
            rule: 'content-section-required',
            message: 'needs a content section',
            severity: 'blocking',
          },
        ],
        fieldSetResolved: true,
      })
    );
    renderBuilder();
    await screen.findByTestId('builder-shell');
    await user.click(screen.getByTestId('builder-publish'));

    await waitFor(() =>
      expect(screen.getByTestId('builder-validation')).toHaveAttribute(
        'data-validation-state',
        'blocking'
      )
    );
    expect(mockPost).toHaveBeenCalledWith('entity-views/person/publish', {});
  });

  it('is disabled for an author who cannot publish', async () => {
    permissions.canPublish = false;
    renderBuilder();
    await screen.findByTestId('builder-shell');
    expect(screen.getByTestId('builder-publish')).toBeDisabled();
  });

  it('is disabled when there is no SAVED draft to publish', async () => {
    /*
      Editing a published view seeds the editor from the active definition at revision 0.
      Nothing is dirty, so the dirty gate lets it through — but no draft row exists for the
      server to promote, and the press could only ever fail.
    */
    mockGet.mockImplementation((url: string) => {
      if (String(url).startsWith('entity-views/person')) {
        return Promise.resolve({
          data: {
            draft: null,
            active: { ...DRAFT, status: 'active', version: 4, revision: 0 },
          },
        });
      }
      return Promise.resolve({ data: {} });
    });
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');
    expect(screen.getByTestId('builder-publish')).toBeDisabled();

    // Saving is the way forward, and an edit is what opens it. Publish stays closed until
    // that save has actually created the draft the server would promote.
    await user.click(screen.getByTestId('library-item-map'));
    await waitFor(() => expect(screen.getByTestId('builder-save')).toBeEnabled());
    expect(screen.getByTestId('builder-publish')).toBeDisabled();
  });
});

describe('the section ceiling holds on every door into it', () => {
  /** A definition sitting exactly on the ceiling, plus one hidden section. */
  function atCeiling() {
    const sections = Array.from({ length: 30 }, (_, index) => ({
      id: `s-${index}`,
      component: 'help-block' as const,
    }));
    return {
      ...DRAFT,
      definition: {
        ...DRAFT.definition,
        sections: [...sections, { id: 'spare', component: 'map', visible: false }],
      },
    };
  }

  beforeEach(() => {
    mockGet.mockImplementation((url: string) => {
      if (String(url).startsWith('entity-views/person')) {
        return Promise.resolve({ data: { draft: atCeiling(), active: null } });
      }
      return Promise.resolve({ data: {} });
    });
  });

  it('refuses the library, the duplicate AND the un-hide at the ceiling', async () => {
    /*
      Gating only the library left two doors open to a composition the server refuses to
      publish (`ENTITYVIEW-024`), which is the exact outcome the editor's ceiling exists to
      prevent: an author should never be able to build a page they cannot publish.
    */
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');
    expect(screen.getByTestId('budget-indicator')).toHaveAttribute('data-budget-tier', 'blocked');

    // The library is closed.
    expect(screen.getByTestId('library-item-map')).toBeDisabled();

    // Duplicate is refused. Asserted on the READOUT rather than on a section count: a
    // bypassed duplicate lands under a generated id, so counting `s-*` would miss it.
    await user.click(screen.getByTestId('canvas-section-chip-s-0'));
    await user.click(screen.getByTestId('canvas-section-duplicate-s-0'));
    expect(screen.getByTestId('budget-indicator')).toHaveTextContent(
      'VIEW_BUILDER.BUDGET.BLOCKED:30,30'
    );

    // And so is un-hiding the spare.
    await user.click(screen.getByTestId('canvas-section-visibility-spare'));
    expect(screen.getByTestId('canvas-section-hidden-spare')).toBeInTheDocument();
    expect(screen.getByTestId('budget-indicator')).toHaveTextContent(
      'VIEW_BUILDER.BUDGET.BLOCKED:30,30'
    );
  });
});

describe('a save does not reset the session', () => {
  it('keeps the selection and the device frame across a successful save', async () => {
    /*
      A save writes the server's echo into the query cache, which hands the load effect a
      new `draft` object. Re-running `load()` spreads the store's INITIAL state, so every
      save used to throw the author back to the desktop frame with nothing selected and the
      inspector blank.
    */
    const user = userEvent.setup();
    mockPut.mockResolvedValue({
      data: { ...DRAFT, revision: 4, definition: DRAFT.definition },
    });
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    await user.click(screen.getByTestId('builder-device-phone'));
    // An edit, so there is something to save.
    await user.click(screen.getByTestId('library-item-map'));
    await user.click(screen.getByTestId('canvas-section-chip-bio'));
    expect(screen.getByTestId('builder-page-frame')).toHaveAttribute('data-device', 'phone');

    await user.click(screen.getByTestId('builder-save'));
    await waitFor(() => expect(mockPut).toHaveBeenCalled());
    await waitFor(() =>
      expect(screen.getByTestId('builder-validation')).toHaveAttribute(
        'data-validation-state',
        'clean'
      )
    );

    expect(screen.getByTestId('builder-page-frame')).toHaveAttribute('data-device', 'phone');
    expect(screen.getByTestId('canvas-section-bio')).toHaveAttribute('data-selected', 'true');
  });
});

// The supersede acknowledgment

describe('publishing a wizard draft over a live view', () => {
  const ACTIVE = { ...DRAFT, status: 'active', version: 3, revision: 1 };

  function withRecord(record: Record<string, unknown>) {
    mockGet.mockImplementation((url: string) =>
      String(url).startsWith('entity-views/person')
        ? Promise.resolve({ data: record })
        : Promise.resolve({ data: {} })
    );
  }

  it('asks first, and publishes nothing until it is acknowledged', async () => {
    // The wizard composes a whole page from an archetype, so an author who arrived through
    // it may not realise what publishing REPLACES.
    withRecord({ draft: { ...DRAFT, generationProvenance: 'wizard' }, active: ACTIVE });
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('builder-publish'));
    const confirm = await screen.findByTestId('builder-supersede-confirm');
    expect(confirm).toHaveTextContent('VIEW_BUILDER.SUPERSEDE.BODY:3');
    // Nothing published yet.
    expect(mockPost).not.toHaveBeenCalledWith('entity-views/person/publish', expect.anything());

    await user.click(screen.getByTestId('builder-supersede-confirm-publish'));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/publish', expect.anything())
    );
  });

  it('cancelling keeps the live page and publishes nothing', async () => {
    withRecord({ draft: { ...DRAFT, generationProvenance: 'wizard' }, active: ACTIVE });
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('builder-publish'));
    await screen.findByTestId('builder-supersede-confirm');
    await user.click(screen.getByText('VIEW_BUILDER.SUPERSEDE.CANCEL'));

    await waitFor(() =>
      expect(screen.queryByTestId('builder-supersede-confirm')).not.toBeInTheDocument()
    );
    expect(mockPost).not.toHaveBeenCalledWith('entity-views/person/publish', expect.anything());
  });

  it('does NOT ask for a hand-authored draft over a live view', async () => {
    // An author who edited the published body knows what they are replacing, and a confirm
    // on every publish is one nobody reads — which is how an acknowledgment stops meaning
    // anything.
    withRecord({ draft: { ...DRAFT, generationProvenance: 'blank' }, active: ACTIVE });
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('builder-publish'));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/publish', expect.anything())
    );
    expect(screen.queryByTestId('builder-supersede-confirm')).not.toBeInTheDocument();
  });

  it('does NOT ask when there is no live view to replace', async () => {
    withRecord({ draft: { ...DRAFT, generationProvenance: 'wizard' }, active: null });
    const user = userEvent.setup();
    renderBuilder();
    await screen.findByTestId('builder-shell');

    await user.click(screen.getByTestId('builder-publish'));
    await waitFor(() =>
      expect(mockPost).toHaveBeenCalledWith('entity-views/person/publish', expect.anything())
    );
    expect(screen.queryByTestId('builder-supersede-confirm')).not.toBeInTheDocument();
  });
});
