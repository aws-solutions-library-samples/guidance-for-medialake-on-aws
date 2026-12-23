/**
 * Tests for LinkRelationshipDialog — the entity-detail "Link" dialog.
 *
 * Focuses on the contract-driven narrowing: only relationship types whose
 * source endpoint admits the source entity's type are offered, and a valid
 * link submits through useCreateRelationship. Design-system primitives are
 * stubbed so the assertions are deterministic (the real RAC Select behaviour
 * is covered by primitive-level tests).
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockUseRelationshipTypes = vi.fn();
const mockUseEntities = vi.fn();
const mockCreateMutate = vi.fn();

vi.mock('../api', async () => {
  // Partial mock: the hooks are stubbed, but `satisfiesEndpointConstraint` and
  // `pairedEndpointTypes` are the REAL implementations — they are the logic under
  // test here, and a stub of either would assert only that the stub was wired up.
  const actual = await vi.importActual<typeof import('../api')>('../api');
  return {
    satisfiesEndpointConstraint: actual.satisfiesEndpointConstraint,
    pairedEndpointTypes: actual.pairedEndpointTypes,
    editableEdgeFields: actual.editableEdgeFields,
    useRelationshipTypes: () => mockUseRelationshipTypes(),
    useEntities: () => mockUseEntities(),
    useCreateRelationship: () => ({ mutate: mockCreateMutate, isPending: false }),
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/config/design-system', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Dialog: ({ children, isOpen }: any) => (isOpen ? <div role="dialog">{children}</div> : null),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled }: any) => (
    <button disabled={isDisabled} onClick={onPress}>
      {children}
    </button>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Select: ({ label, items, onSelectionChange }: any) => (
    <div>
      <span>{label}</span>
      <ul>
        {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
        {(items ?? []).map((it: any) => (
          <li key={it.id} data-testid="option">
            {/* Clickable so a test can drive the type → target sequence the real
                RAC Select drives; the label text stays the node's text content so
                the simpler assertions keep working. */}
            <button onClick={() => onSelectionChange?.(it.id)}>
              {it.displayName ?? it.name ?? it.label}
            </button>
          </li>
        ))}
      </ul>
    </div>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  SelectItem: ({ children }: any) => <span>{children}</span>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Input: ({ label, value, onChange, isInvalid }: any) => (
    <label>
      {label}
      <input
        aria-label={label}
        aria-invalid={isInvalid ? 'true' : undefined}
        value={value}
        onChange={(event) => onChange?.(event.target.value)}
      />
    </label>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Checkbox: ({ children, isSelected, onChange }: any) => (
    <label>
      <input
        type="checkbox"
        checked={Boolean(isSelected)}
        onChange={(event) => onChange?.(event.target.checked)}
      />
      {children}
    </label>
  ),
  Spinner: () => <div>spinner</div>,
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { ApiError } from '@/shared/api';
import { toast } from '@/config/design-system';
import { LinkRelationshipDialog } from './LinkRelationshipDialog';

function memberOf(sourceTypes: string[]) {
  return {
    id: 'memberOf',
    displayName: 'Member Of',
    reverseLabel: 'hasMember',
    sourceTypes,
    targetTypes: ['organization'],
    cardinality: 'many_to_one',
    allowCircular: false,
    endpointConstraints: {},
    origin: 'tenant',
  };
}

/**
 * The case type-level endpoints cannot express: both endpoints are `person`
 * (identity kind is a field, not an entity type), so only the kind constraint
 * distinguishes the two ends. No seeded contract does this
 * since `portrays` was retired in favour of `depicts` → `character`; a tenant may
 * still author one, so the mechanism is exercised with such a contract.
 */
function flaggedFor() {
  return {
    id: 'flagged-for',
    displayName: 'Flagged for',
    reverseLabel: 'flags',
    sourceTypes: ['person'],
    targetTypes: ['person'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints: {
      source: { entityTypeId: 'person', fields: { identityKind: ['human_person'] } },
      target: {
        entityTypeId: 'person',
        fields: { identityKind: ['unknown_recurring_identity'] },
      },
    },
    origin: 'tenant',
  };
}

function person(id: string, name: string, identityKind?: string) {
  return { id, name, entityTypeId: 'person', identityKind };
}

/**
 * The slice-2 shape of `depicts`: ONE contract, two legal pairings. The endpoint
 * lists are the union (`location | person` → `narrative-location | character`), so
 * narrowing by the lists alone would offer a location a character and a person a
 * narrative location — both refused at link time with SCHEMA-023.
 */
function depicts() {
  return {
    id: 'depicts',
    displayName: 'Depicts',
    reverseLabel: 'depictedBy',
    sourceTypes: ['location', 'person'],
    targetTypes: ['narrative-location', 'character'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints: {},
    endpointPairs: [
      { source: 'location', target: 'narrative-location', edgeValues: {} },
      { source: 'person', target: 'character', edgeValues: { depictionType: 'portrayal' } },
    ],
    origin: 'system',
  };
}

function entity(id: string, name: string, entityTypeId: string) {
  return { id, name, entityTypeId };
}

describe('LinkRelationshipDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseEntities.mockReturnValue({ data: [] });
  });

  it('offers relationship types whose source endpoint admits the entity type', () => {
    mockUseRelationshipTypes.mockReturnValue({ data: [memberOf(['person'])], isLoading: false });

    render(
      <LinkRelationshipDialog
        isOpen
        onClose={() => {}}
        sourceEntityId="e-1"
        sourceEntityTypeId="person"
      />
    );

    expect(screen.getByText('LINK.TYPE_LABEL')).toBeInTheDocument();
    expect(screen.getByText('Member Of')).toBeInTheDocument();
  });

  it('filters out relationship types whose source endpoint excludes the entity type', () => {
    mockUseRelationshipTypes.mockReturnValue({
      data: [memberOf(['organization'])],
      isLoading: false,
    });

    render(
      <LinkRelationshipDialog
        isOpen
        onClose={() => {}}
        sourceEntityId="e-1"
        sourceEntityTypeId="person"
      />
    );

    expect(screen.getByText('LINK.NO_TYPES')).toBeInTheDocument();
    expect(screen.queryByText('Member Of')).not.toBeInTheDocument();
  });

  describe('kind-aware endpoint constraints', () => {
    it('offers a kind-constrained type to an entity of the admitted kind', () => {
      mockUseRelationshipTypes.mockReturnValue({ data: [flaggedFor()], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-reviewer"
          sourceEntityTypeId="person"
          sourceIdentityKind="human_person"
        />
      );

      expect(screen.getByText('Flagged for')).toBeInTheDocument();
    });

    it('withholds it from an entity of another kind, although its TYPE is admitted', () => {
      // sourceTypes says `person` and an unnamed face IS a person, so type-level
      // filtering alone would offer a link that can only 422.
      mockUseRelationshipTypes.mockReturnValue({ data: [flaggedFor()], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-face"
          sourceEntityTypeId="person"
          sourceIdentityKind="unknown_recurring_identity"
        />
      );

      expect(screen.getByText('LINK.NO_TYPES')).toBeInTheDocument();
    });

    it('withholds it from an entity with no kind at all', () => {
      // Matches the server: an unset discriminator FAILS the constraint.
      mockUseRelationshipTypes.mockReturnValue({ data: [flaggedFor()], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-1"
          sourceEntityTypeId="person"
        />
      );

      expect(screen.getByText('LINK.NO_TYPES')).toBeInTheDocument();
    });

    it('still offers an unconstrained type to an entity with no kind', () => {
      mockUseRelationshipTypes.mockReturnValue({ data: [memberOf(['person'])], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-1"
          sourceEntityTypeId="person"
        />
      );

      expect(screen.getByText('Member Of')).toBeInTheDocument();
    });

    it('narrows the TARGET list to the admitted kind once the type is picked', async () => {
      // The target half of the constraint. `targetTypes` is `['person']`, so
      // without the kind check every one of these would be offered.
      mockUseRelationshipTypes.mockReturnValue({ data: [flaggedFor()], isLoading: false });
      mockUseEntities.mockReturnValue({
        data: [
          person('e-face-7', 'Face 7', 'unknown_recurring_identity'),
          person('e-face-9', 'Face 9', 'unknown_recurring_identity'),
          person('e-human', 'Another Person', 'human_person'),
          person('e-nokind', 'No Kind'),
        ],
      });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-reviewer"
          sourceEntityTypeId="person"
          sourceIdentityKind="human_person"
        />
      );

      await userEvent.click(screen.getByRole('button', { name: 'Flagged for' }));

      expect(screen.getByText('LINK.TARGET_LABEL')).toBeInTheDocument();
      expect(screen.getByText('Face 7')).toBeInTheDocument();
      expect(screen.getByText('Face 9')).toBeInTheDocument();
      expect(screen.queryByText('Another Person')).not.toBeInTheDocument();
      expect(screen.queryByText('No Kind')).not.toBeInTheDocument();
    });
  });

  describe('endpoint pairs', () => {
    const CANDIDATES = [
      entity('e-nl', 'Lantern House', 'narrative-location'),
      entity('e-char', 'Ada Lantern', 'character'),
      entity('e-loc2', 'Stage 12', 'location'),
    ];

    it('offers ONLY the pair targets for a location source, not the targetTypes union', async () => {
      mockUseRelationshipTypes.mockReturnValue({ data: [depicts()], isLoading: false });
      mockUseEntities.mockReturnValue({ data: CANDIDATES });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-loc"
          sourceEntityTypeId="location"
        />
      );

      await userEvent.click(screen.getByRole('button', { name: 'Depicts' }));

      // `targetTypes` lists `character` too — only the (location → narrative-location)
      // pair says a location cannot depict one.
      expect(screen.getByText('Lantern House')).toBeInTheDocument();
      expect(screen.queryByText('Ada Lantern')).not.toBeInTheDocument();
      expect(screen.queryByText('Stage 12')).not.toBeInTheDocument();
    });

    it('offers the OTHER pair’s target to a person source', async () => {
      mockUseRelationshipTypes.mockReturnValue({ data: [depicts()], isLoading: false });
      mockUseEntities.mockReturnValue({ data: CANDIDATES });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-actor"
          sourceEntityTypeId="person"
        />
      );

      await userEvent.click(screen.getByRole('button', { name: 'Depicts' }));

      expect(screen.getByText('Ada Lantern')).toBeInTheDocument();
      expect(screen.queryByText('Lantern House')).not.toBeInTheDocument();
    });

    it('withholds the type when the source is listed but NO pair starts from it', () => {
      // `asset` is a listed source, but no declared pair begins with it — every link
      // would be refused, so the type must not be offered at all.
      const withAsset = { ...depicts(), sourceTypes: ['location', 'person', 'asset'] };
      mockUseRelationshipTypes.mockReturnValue({ data: [withAsset], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="a-1"
          sourceEntityTypeId="asset"
        />
      );

      expect(screen.getByText('LINK.NO_TYPES')).toBeInTheDocument();
      expect(screen.queryByText('Depicts')).not.toBeInTheDocument();
    });

    it('keeps the raw targetTypes narrowing for a contract that declares no pairs', async () => {
      mockUseRelationshipTypes.mockReturnValue({ data: [memberOf(['person'])], isLoading: false });
      mockUseEntities.mockReturnValue({
        data: [entity('o-1', 'Acme', 'organization'), entity('p-2', 'Someone', 'person')],
      });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-1"
          sourceEntityTypeId="person"
        />
      );

      await userEvent.click(screen.getByRole('button', { name: 'Member Of' }));

      expect(screen.getByText('Acme')).toBeInTheDocument();
      expect(screen.queryByText('Someone')).not.toBeInTheDocument();
    });
  });

  describe('edge fields', () => {
    function depictsWithFields() {
      return {
        ...depicts(),
        endpointPairs: [
          {
            source: 'location',
            target: 'narrative-location',
            edgeValues: { depictionType: 'depiction' },
          },
        ],
        edgeFields: [
          {
            name: 'depictionType',
            displayName: 'Depiction Type',
            type: 'enum',
            allowedValues: ['depiction', 'portrayal'],
            required: false,
            editable: false,
            systemDefined: true,
          },
          {
            name: 'depictionScope',
            displayName: 'Depiction Scope',
            type: 'enum',
            allowedValues: ['exterior', 'interior'],
            required: false,
            editable: true,
            systemDefined: false,
          },
          {
            name: 'startDate',
            displayName: 'Start Date',
            type: 'date',
            allowedValues: null,
            required: false,
            editable: true,
            systemDefined: false,
          },
        ],
      };
    }

    async function pickStageToHouse() {
      mockUseRelationshipTypes.mockReturnValue({ data: [depictsWithFields()], isLoading: false });
      mockUseEntities.mockReturnValue({
        data: [entity('nl-1', 'Lantern House', 'narrative-location')],
      });
      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="loc-1"
          sourceEntityTypeId="location"
        />
      );
      await userEvent.click(screen.getByRole('button', { name: 'Depicts' }));
      await userEvent.click(screen.getByRole('button', { name: 'Lantern House' }));
    }

    it('offers the editable fields once a target is chosen, never the stamped one', async () => {
      await pickStageToHouse();

      expect(screen.getByText('LINK.DETAILS_TITLE')).toBeInTheDocument();
      expect(screen.getByText('Depiction Scope')).toBeInTheDocument();
      expect(screen.getByLabelText('Start Date')).toBeInTheDocument();
      expect(screen.queryByText('Depiction Type')).not.toBeInTheDocument();
    });

    it('sends only the values a person set, in their declared types', async () => {
      await pickStageToHouse();
      await userEvent.click(
        screen.getByRole('button', { name: 'VIEW_RENDERER.EDGE_VALUE.DEPICTION_SCOPE_INTERIOR' })
      );
      await userEvent.type(screen.getByLabelText('Start Date'), '2009-04');
      await userEvent.click(screen.getByRole('button', { name: 'LINK.SUBMIT' }));

      expect(mockCreateMutate).toHaveBeenCalledWith(
        {
          relationshipType: 'depicts',
          targetEntityId: 'nl-1',
          metadata: { depictionScope: 'interior', startDate: '2009-04' },
        },
        expect.anything()
      );
    });

    it('sends no metadata at all when nothing was set', async () => {
      await pickStageToHouse();
      await userEvent.click(screen.getByRole('button', { name: 'LINK.SUBMIT' }));

      expect(mockCreateMutate).toHaveBeenCalledWith(
        { relationshipType: 'depicts', targetEntityId: 'nl-1' },
        expect.anything()
      );
    });

    it("shows the service's own message when it refuses the link's metadata", async () => {
      await pickStageToHouse();
      await userEvent.click(screen.getByRole('button', { name: 'LINK.SUBMIT' }));
      const options = mockCreateMutate.mock.calls[0][1] as {
        onError: (error: unknown) => void;
      };

      const refusal = new ApiError({
        status: 422,
        error: {
          code: 'ENT_EDGE_METADATA_INVALID',
          message: "'rol' is not a field of relationship 'depicts'; it accepts: depictionScope",
          correlationId: 'c-1',
          timestamp: '2026-12-21T00:00:00Z',
        },
      } as ConstructorParameters<typeof ApiError>[0]);
      options.onError(refusal);
      expect(toast.error).toHaveBeenCalledWith(refusal.message);

      options.onError(new Error('boom'));
      expect(toast.error).toHaveBeenLastCalledWith('LINK.ERROR');
    });

    it('holds the submit while a date is not one the server accepts', async () => {
      await pickStageToHouse();
      await userEvent.type(screen.getByLabelText('Start Date'), 'last summer');

      expect(screen.getByText('LINK.DATE_INVALID')).toBeInTheDocument();
      expect(screen.getByLabelText('Start Date')).toHaveAttribute('aria-invalid', 'true');
      expect(screen.getByRole('button', { name: 'LINK.SUBMIT' })).toBeDisabled();
    });
  });
});
