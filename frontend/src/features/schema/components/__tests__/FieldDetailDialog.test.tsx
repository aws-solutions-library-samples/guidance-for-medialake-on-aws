/**
 * A field's detail: where it is used, display edits, delete only while unused.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  supportedLanguages: [
    { code: 'en', name: 'English', nativeName: 'English', dir: 'ltr' },
    { code: 'fr', name: 'French', nativeName: 'Français', dir: 'ltr' },
  ],
  useI18n: () => ({
    t: (key: string, options?: Record<string, unknown>) =>
      options ? `${key} ${JSON.stringify(options)}` : key,
  }),
}));

const { update, remove } = vi.hoisted(() => ({ update: vi.fn(), remove: vi.fn() }));
vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    preconditionFailure: actual.preconditionFailure,
    schemaErrorMessage: actual.schemaErrorMessage,
    useUpdateSchemaField: () => ({ mutate: update, isPending: false }),
    useDeleteSchemaField: () => ({ mutate: remove, isPending: false }),
  };
});
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { ApiError } from '@/shared/api';
import { FieldDetailDialog } from '../FieldDetailDialog';
import type { SchemaField } from '../../types';

const FIELD = {
  fieldId: 'fld-1',
  type: 'string',
  origin: 'tenant',
  displayName: 'Headline',
  description: '',
  immutable: false,
  referencedByPublishedMajors: [],
} as unknown as SchemaField;

beforeEach(() => {
  update.mockReset();
  remove.mockReset();
});

describe('FieldDetailDialog', () => {
  it('saves a new display name', async () => {
    render(<FieldDetailDialog field={FIELD} canEdit canDelete={false} onClose={vi.fn()} />);
    const name = screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' });
    await userEvent.clear(name);
    await userEvent.type(name, 'Title');
    await userEvent.click(screen.getByText('common:ACTIONS.SAVE'));
    expect(update.mock.calls[0][0]).toEqual({
      fieldId: 'fld-1',
      displayName: 'Title',
      description: '',
      displayNames: {},
    });
  });

  it('offers a unit pick on a number field and saves the closed-set unit', async () => {
    render(
      <FieldDetailDialog
        field={{ ...FIELD, type: 'number', unit: null } as SchemaField}
        canEdit
        canDelete={false}
        onClose={vi.fn()}
      />
    );
    expect(screen.queryByRole('textbox', { name: /UNIT/ })).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId('field-unit-select'));
    await userEvent.click(await screen.findByRole('option', { name: 'FIELDS.UNITS.BYTES' }));
    await userEvent.click(screen.getByText('common:ACTIONS.SAVE'));
    expect(update.mock.calls[0][0]).toMatchObject({ fieldId: 'fld-1', unit: 'bytes' });
  });

  describe('value names of an enum field', () => {
    const ENUM_FIELD = {
      ...FIELD,
      type: 'enum',
      constraints: { enum: ['live', 'final'] },
      valueNames: { live: { en: 'In progress', fr: 'En cours' } },
    } as unknown as SchemaField;

    it('has a row per language for each of its own values, and nothing for others', () => {
      render(<FieldDetailDialog field={ENUM_FIELD} canEdit canDelete={false} onClose={vi.fn()} />);
      const live = screen.getByTestId('value-names-live');
      expect(live).toBeInTheDocument();
      expect(screen.getByTestId('value-names-final')).toBeInTheDocument();
      expect(screen.queryByTestId('value-names-other')).not.toBeInTheDocument();
      // English has a row too: a value has no default text.
      expect(screen.getByRole('textbox', { name: /live.*English/ })).toHaveValue('In progress');
      expect(screen.getByRole('textbox', { name: /live.*Français/ })).toHaveValue('En cours');
    });

    it('saves the whole map, dropping blank rows', async () => {
      render(<FieldDetailDialog field={ENUM_FIELD} canEdit canDelete={false} onClose={vi.fn()} />);
      await userEvent.type(screen.getByRole('textbox', { name: /final.*English/ }), 'Settled');
      await userEvent.click(screen.getByText('common:ACTIONS.SAVE'));
      expect(update.mock.calls[0][0]).toMatchObject({
        valueNames: {
          live: { en: 'In progress', fr: 'En cours' },
          final: { en: 'Settled' },
        },
      });
    });

    it('on an open enum, has a row for each value the catalog already names', () => {
      const open = {
        ...ENUM_FIELD,
        constraints: {},
        valueNames: { programme_frame: { en: 'Programme frame', fr: "Cadre d'émission" } },
      } as unknown as SchemaField;
      render(<FieldDetailDialog field={open} canEdit canDelete={false} onClose={vi.fn()} />);
      expect(screen.getByTestId('value-names-programme_frame')).toBeInTheDocument();
      expect(screen.getByRole('textbox', { name: /programme_frame.*Français/ })).toHaveValue(
        "Cadre d'émission"
      );
    });

    it('shows a reader the names without a way to change them', () => {
      render(
        <FieldDetailDialog field={ENUM_FIELD} canEdit={false} canDelete={false} onClose={vi.fn()} />
      );
      expect(screen.getByRole('textbox', { name: /live.*English/ })).toBeDisabled();
    });

    it('is not offered on a field that is not an enum, and not sent for one', async () => {
      render(<FieldDetailDialog field={FIELD} canEdit canDelete={false} onClose={vi.fn()} />);
      expect(screen.queryByTestId('field-value-names')).not.toBeInTheDocument();
      const name = screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' });
      await userEvent.type(name, ' x');
      await userEvent.click(screen.getByText('common:ACTIONS.SAVE'));
      expect(update.mock.calls[0][0]).not.toHaveProperty('valueNames');
    });
  });

  it('offers no unit pick on a string field', () => {
    render(<FieldDetailDialog field={FIELD} canEdit canDelete={false} onClose={vi.fn()} />);
    expect(screen.queryByTestId('field-unit-select')).not.toBeInTheDocument();
    expect(screen.queryByTestId('field-unit-readonly')).not.toBeInTheDocument();
  });

  it('shows the unit as read-only text once a published version references the field', async () => {
    render(
      <FieldDetailDialog
        field={
          {
            ...FIELD,
            type: 'integer',
            unit: 'ms',
            immutable: true,
            referencedByPublishedMajors: ['blk-9@2'],
          } as SchemaField
        }
        canEdit
        canDelete={false}
        onClose={vi.fn()}
      />
    );
    expect(screen.getByTestId('field-unit-readonly')).toHaveTextContent('FIELDS.UNITS.MS');
    expect(screen.queryByTestId('field-unit-select')).not.toBeInTheDocument();
    // A display-name change still saves, and the frozen unit is not sent.
    const name = screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' });
    await userEvent.type(name, ' x');
    await userEvent.click(screen.getByText('common:ACTIONS.SAVE'));
    expect(update.mock.calls[0][0]).not.toHaveProperty('unit');
  });

  it('edits the display name of each other language, one row per language', async () => {
    render(
      <FieldDetailDialog
        field={{ ...FIELD, displayNames: { fr: 'Titre' } } as SchemaField}
        canEdit
        canDelete={false}
        onClose={vi.fn()}
      />
    );
    const fr = screen.getByRole('textbox', { name: /FIELDS.DISPLAY_NAME_IN.*Français/ });
    expect(fr).toHaveValue('Titre');
    // The default language is the display name itself and has no row.
    expect(screen.queryByRole('textbox', { name: /English/ })).not.toBeInTheDocument();
    await userEvent.clear(fr);
    await userEvent.type(fr, 'Gros titre');
    await userEvent.click(screen.getByText('common:ACTIONS.SAVE'));
    expect(update.mock.calls[0][0]).toMatchObject({ displayNames: { fr: 'Gros titre' } });
  });

  it('deletes an unused field after a confirm, and shows a refusal', async () => {
    remove.mockImplementation((_id, { onError }) =>
      onError(
        new ApiError({
          status: 409,
          error: { code: 'SCHEMA-075', message: 'Field fld-1 is used by blk@1' },
        } as never)
      )
    );
    render(<FieldDetailDialog field={FIELD} canEdit canDelete onClose={vi.fn()} />);
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.DELETE' }));
    await userEvent.click(screen.getByRole('button', { name: 'common:ACTIONS.DELETE' }));
    expect(remove).toHaveBeenCalledWith('fld-1', expect.anything());
    expect(screen.getByRole('alert')).toHaveTextContent(
      'Field fld-1 is used by blk@1 (SCHEMA-075)'
    );
  });

  it('lists where a used field is published and refuses its delete with the reason', () => {
    render(
      <FieldDetailDialog
        field={{ ...FIELD, immutable: true, referencedByPublishedMajors: ['blk-9@2'] }}
        canEdit
        canDelete
        onClose={vi.fn()}
      />
    );
    expect(screen.getByText('blk-9@2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'common:ACTIONS.DELETE' })).toBeDisabled();
    expect(screen.getByText('FIELDS.DELETE_USED')).toBeInTheDocument();
  });

  it('a reader edits nothing and is not offered delete', () => {
    render(<FieldDetailDialog field={FIELD} canEdit={false} canDelete={false} onClose={vi.fn()} />);
    expect(screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' })).toBeDisabled();
    expect(screen.queryByText('common:ACTIONS.SAVE')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'common:ACTIONS.DELETE' })).not.toBeInTheDocument();
  });
});
