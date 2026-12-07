/**
 * `EntityFieldsDropdown` — the per-type row picker for entity cards.
 *
 * The behaviour worth guarding above all others is the ABSENT preference. An entity card's
 * rows are the type's authored `listColumns`, and the store's per-type map starts empty for
 * everyone; if "absent" were read as "nothing visible", every card in the product would lose
 * its rows the moment this control shipped. So absent must mean "no preference → the author's
 * default", and the first uncheck must write the full list MINUS one rather than a
 * one-element list.
 *
 * The preference is read through a PROBE rather than `getState()`, because
 * `cardPreferencesStore` documents "never export the internal store directly" — so the public
 * hooks are the only supported way in, and testing through them also proves the component and
 * a reader see the same value.
 */

import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

import { EntityFieldsDropdown } from '../EntityFieldsDropdown';
import {
  useCardPreferencesActions,
  useEntityFieldPreferences,
} from '@/stores/cardPreferencesStore';
import type { EntityIdentity } from '../../view-renderer/identity';

function identity(overrides: Partial<EntityIdentity> = {}): EntityIdentity {
  return {
    slug: 'person',
    label: 'Person',
    icon: 'user',
    isKnown: true,
    presentation: {
      titleField: 'name',
      listColumns: ['name', 'identityKind', 'verificationState', 'aliases'],
    },
    ...overrides,
  } as EntityIdentity;
}

const groups = [{ typeId: 'person', identity: identity() }];

/**
 * Reads the preference back out, and offers the reset the suite needs between tests.
 *
 * The store is a persisted singleton, so state survives from one test to the next; the reset
 * is a rendered BUTTON rather than a `beforeEach` reaching into the module, because the store
 * is deliberately not exported and a component may not reassign a module-level binding
 * (`react-hooks/globals`).
 */
function Probe() {
  const { resetPreferences } = useCardPreferencesActions();
  const { visibleFieldsByType } = useEntityFieldPreferences();
  return (
    <>
      <button type="button" data-testid="reset-all" onClick={() => resetPreferences()}>
        reset
      </button>
      <output data-testid="prefs">{JSON.stringify(visibleFieldsByType)}</output>
    </>
  );
}

/** The stored list for a type, or `null` for "no preference". */
function visibleFor(typeId: string): string[] | null {
  const map = JSON.parse(screen.getByTestId('prefs').textContent || '{}') as Record<
    string,
    string[]
  >;
  return map[typeId] ?? null;
}

async function renderPanel(withGroups = groups) {
  render(
    <>
      <Probe />
      <EntityFieldsDropdown groups={withGroups} />
    </>
  );
  const user = userEvent.setup();
  // Clear anything a previous test stored in the persisted singleton.
  await user.click(screen.getByTestId('reset-all'));
  await user.click(screen.getByTestId('entity-fields-dropdown-trigger'));
  return user;
}

describe('the rows it offers', () => {
  it('offers the type’s authored columns MINUS the one the title renders', async () => {
    await renderPanel();

    /*
      `name` is the `titleField`, so the card renders it as the heading and never as a row —
      a checkbox for it would be a control that does nothing. Both this dropdown and the card
      read `entityCardColumnPaths`, which is what keeps them from drifting apart.
    */
    expect(screen.queryByTestId('entity-field-person-name')).not.toBeInTheDocument();
    expect(screen.getByTestId('entity-field-person-identityKind')).toBeInTheDocument();
    expect(screen.getByTestId('entity-field-person-verificationState')).toBeInTheDocument();
    expect(screen.getByTestId('entity-field-person-aliases')).toBeInTheDocument();
  });

  it('humanizes the path, so a row reads "Identity kind" and not "identityKind"', async () => {
    await renderPanel();

    expect(screen.getByLabelText('Identity kind')).toBeInTheDocument();
  });

  it('shows an empty state for a type that authors no columns', async () => {
    await renderPanel([{ typeId: 'ghost', identity: identity({ presentation: null }) }]);

    expect(screen.getByTestId('entity-fields-dropdown-panel')).toHaveTextContent(
      'No configurable fields for the types on screen'
    );
  });
});

describe('the absent preference', () => {
  it('shows every row as checked when nothing is stored', async () => {
    await renderPanel();

    expect(visibleFor('person')).toBeNull();
    // Role + accessible name rather than the testid: the testid sits on the RAC wrapper,
    // and `toBeChecked` needs the input the assistive layer actually sees.
    for (const label of ['Identity kind', 'Verification state', 'Aliases']) {
      expect(screen.getByRole('checkbox', { name: label })).toBeChecked();
    }
  });

  it('writes the FULL list minus one on the first uncheck, not a one-element list', async () => {
    /*
      The bug this exists for. `toggleEntityField` on an absent type produces `[thatField]` —
      so unchecking one row would read back as "only that row is visible", inverting the
      user's action. Every write here therefore sends the whole explicit list.
    */
    const user = await renderPanel();

    await user.click(screen.getByRole('checkbox', { name: 'Verification state' }));

    expect(visibleFor('person')).toEqual(['identityKind', 'aliases']);
  });

  it('keeps the author’s ORDER when re-checking, not click order', async () => {
    const user = await renderPanel();

    await user.click(screen.getByRole('checkbox', { name: 'Identity kind' }));
    await user.click(screen.getByRole('checkbox', { name: 'Identity kind' }));

    // Re-checked last but authored first, so it returns to the FRONT. The card renders the
    // author's order; a preference carrying click order would silently reorder the card.
    expect(visibleFor('person')).toEqual(['identityKind', 'verificationState', 'aliases']);
  });

  it('can reach the empty list — unchecking everything is a real choice', async () => {
    const user = await renderPanel();

    for (const label of ['Identity kind', 'Verification state', 'Aliases']) {
      await user.click(screen.getByRole('checkbox', { name: label }));
    }

    // `[]`, NOT `null`: empty means "the user hid every row", where null would fall back to
    // the author's default and silently undo them.
    expect(visibleFor('person')).toEqual([]);
  });
});

describe('reset', () => {
  it('is offered only once a preference exists, and deletes it', async () => {
    const user = await renderPanel();

    expect(screen.queryByTestId('entity-fields-reset-person')).not.toBeInTheDocument();

    await user.click(screen.getByRole('checkbox', { name: 'Aliases' }));
    await user.click(screen.getByTestId('entity-fields-reset-person'));

    // Back to ABSENT, which restores the author's default rather than pinning whatever the
    // default happened to be at this moment.
    expect(visibleFor('person')).toBeNull();
  });
});

describe('more than one type on screen', () => {
  it('keeps each type’s selection independent', async () => {
    const episode = identity({
      slug: 'episode',
      label: 'Episode',
      presentation: { titleField: 'name', listColumns: ['airDate', 'venue'] },
    });
    const user = await renderPanel([...groups, { typeId: 'episode', identity: episode }]);

    await user.click(screen.getByRole('checkbox', { name: 'Venue' }));

    expect(visibleFor('episode')).toEqual(['airDate']);
    // Untouched, so still on the author's default.
    expect(visibleFor('person')).toBeNull();
  });
});

describe('a type with MORE columns than the card shows', () => {
  /*
    Every other case in this file uses three editable columns, which is exactly
    `MAX_SUMMARY_COLUMNS` — so "all checked" and "the default is checked" coincide and the bug
    below was invisible. The seeded `person` type has three too. A five-column type separates
    them.
  */
  const wide = identity({
    slug: 'wide',
    label: 'Wide',
    presentation: { titleField: 'name', listColumns: ['name', 'a', 'b', 'c', 'd', 'e'] },
  });
  const wideGroups = [{ typeId: 'wide', identity: wide }];

  it('checks only the rows the card actually shows, not every row', async () => {
    await renderPanel(wideGroups);

    // The card renders the author's first three; d and e are not on it, so their boxes must
    // not claim they are.
    for (const label of ['A', 'B', 'C']) {
      expect(screen.getByRole('checkbox', { name: label })).toBeChecked();
    }
    for (const label of ['D', 'E']) {
      expect(screen.getByRole('checkbox', { name: label })).not.toBeChecked();
    }
  });

  it('unchecking a shown row REMOVES it and adds nothing', async () => {
    /*
      The regression. `isVisible` feeds the write as well as the checkbox, so when it answered
      "true" for every path, unchecking `a` wrote `[b,c,d,e]` — and because an explicit
      selection defeats the cap, d and e appeared. The user removed one row and gained two.
    */
    const user = await renderPanel(wideGroups);

    await user.click(screen.getByRole('checkbox', { name: 'A' }));

    expect(visibleFor('wide')).toEqual(['b', 'c']);
  });

  it('checking a hidden row adds exactly that row, defeating the cap deliberately', async () => {
    const user = await renderPanel(wideGroups);

    await user.click(screen.getByRole('checkbox', { name: 'D' }));

    // Four rows: the cap is a DEFAULT, and an explicit selection is honoured in full.
    expect(visibleFor('wide')).toEqual(['a', 'b', 'c', 'd']);
  });
});
