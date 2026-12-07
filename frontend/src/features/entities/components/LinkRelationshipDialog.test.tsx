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
  // Partial mock: the hooks are stubbed, but `satisfiesEndpointConstraint` is the
  // REAL implementation — it is the logic under test here, and a stub of it would
  // assert only that the stub was wired up.
  const actual = await vi.importActual<typeof import('../api')>('../api');
  return {
    satisfiesEndpointConstraint: actual.satisfiesEndpointConstraint,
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
            <button onClick={() => onSelectionChange?.(it.id)}>{it.displayName ?? it.name}</button>
          </li>
        ))}
      </ul>
    </div>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  SelectItem: ({ children }: any) => <span>{children}</span>,
  Spinner: () => <div>spinner</div>,
  toast: { success: vi.fn(), error: vi.fn() },
}));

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
 * distinguishes an actor from the character they play.
 */
function portrays() {
  return {
    id: 'portrays',
    displayName: 'Portrays',
    reverseLabel: 'portrayedBy',
    sourceTypes: ['person'],
    targetTypes: ['person'],
    cardinality: 'many_to_many',
    allowCircular: false,
    endpointConstraints: {
      source: { entityTypeId: 'person', fields: { identityKind: ['human_person'] } },
      target: {
        entityTypeId: 'person',
        fields: { identityKind: ['fictional_character', 'animated_character'] },
      },
    },
    origin: 'system',
  };
}

function person(id: string, name: string, identityKind?: string) {
  return { id, name, entityTypeId: 'person', identityKind };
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
    it('offers portrays to a human person', () => {
      mockUseRelationshipTypes.mockReturnValue({ data: [portrays()], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-actor"
          sourceEntityTypeId="person"
          sourceIdentityKind="human_person"
        />
      );

      expect(screen.getByText('Portrays')).toBeInTheDocument();
    });

    it('withholds portrays from a character, although its TYPE is admitted', () => {
      // sourceTypes says `person` and a character IS a person, so type-level
      // filtering alone would offer a link that can only 422.
      mockUseRelationshipTypes.mockReturnValue({ data: [portrays()], isLoading: false });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-char"
          sourceEntityTypeId="person"
          sourceIdentityKind="fictional_character"
        />
      );

      expect(screen.getByText('LINK.NO_TYPES')).toBeInTheDocument();
    });

    it('withholds portrays from an entity with no kind at all', () => {
      // Matches the server: an unset discriminator FAILS the constraint.
      mockUseRelationshipTypes.mockReturnValue({ data: [portrays()], isLoading: false });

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

    it('narrows the TARGET list to portrayable kinds once portrays is picked', async () => {
      // The target half of the constraint. `targetTypes` is `['person']`, so
      // without the kind check every one of these would be offered.
      mockUseRelationshipTypes.mockReturnValue({ data: [portrays()], isLoading: false });
      mockUseEntities.mockReturnValue({
        data: [
          person('e-char', 'A Character', 'fictional_character'),
          person('e-toon', 'A Toon', 'animated_character'),
          person('e-human', 'Another Actor', 'human_person'),
          person('e-nokind', 'No Kind'),
        ],
      });

      render(
        <LinkRelationshipDialog
          isOpen
          onClose={() => {}}
          sourceEntityId="e-actor"
          sourceEntityTypeId="person"
          sourceIdentityKind="human_person"
        />
      );

      await userEvent.click(screen.getByRole('button', { name: 'Portrays' }));

      expect(screen.getByText('LINK.TARGET_LABEL')).toBeInTheDocument();
      expect(screen.getByText('A Character')).toBeInTheDocument();
      expect(screen.getByText('A Toon')).toBeInTheDocument();
      expect(screen.queryByText('Another Actor')).not.toBeInTheDocument();
      expect(screen.queryByText('No Kind')).not.toBeInTheDocument();
    });
  });
});
