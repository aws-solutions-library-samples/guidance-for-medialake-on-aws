/**
 * The create-field dialog's unit and translated names: the unit is a pick from the closed set
 * for a number or integer field and never free text; each language the app ships besides the
 * default has a display-name row.
 */
import { describe, expect, it, vi } from 'vitest';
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

import { CreateFieldDialog } from '../CreateFieldDialog';
import { FIELD_UNITS } from '../../domain';

const open = (onSubmit = vi.fn()) => {
  render(<CreateFieldDialog isOpen onClose={vi.fn()} onSubmit={onSubmit} isPending={false} />);
  return onSubmit;
};

const pickType = async (type: string) => {
  await userEvent.click(screen.getByRole('button', { name: /FIELDS\.FIELD_TYPE/ }));
  await userEvent.click(await screen.findByRole('option', { name: type }));
};

describe('CreateFieldDialog unit', () => {
  it('offers no unit on a string field', () => {
    open();
    expect(screen.queryByTestId('field-unit-select')).toBeNull();
  });

  it('lists the ten units of the closed set on a number field, and no free text input', async () => {
    open();
    await pickType('number');
    expect(screen.queryByRole('textbox', { name: /FIELDS\.FIELD_UNIT/ })).toBeNull();
    await userEvent.click(screen.getByTestId('field-unit-select'));
    const options = await screen.findAllByRole('option');
    expect(options).toHaveLength(FIELD_UNITS.length);
    expect(options.map((option) => option.textContent)).toEqual(
      FIELD_UNITS.map((unit) => `FIELDS.UNITS.${unit.toUpperCase()}`)
    );
  });

  it('offers the same set on an integer field and sends the picked unit', async () => {
    const onSubmit = open();
    await userEvent.type(
      screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' }),
      'Weight'
    );
    await pickType('integer');
    await userEvent.click(screen.getByTestId('field-unit-select'));
    await userEvent.click(await screen.findByRole('option', { name: 'FIELDS.UNITS.BYTES' }));
    await userEvent.click(screen.getByRole('button', { name: 'FIELDS.CREATE_SUBMIT' }));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      type: 'integer',
      displayName: 'Weight',
      unit: 'bytes',
    });
  });

  it('sends no unit when none is picked, and none after the type changes to a string', async () => {
    const onSubmit = open();
    await userEvent.type(
      screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' }),
      'Weight'
    );
    await pickType('number');
    await userEvent.click(screen.getByTestId('field-unit-select'));
    await userEvent.click(await screen.findByRole('option', { name: 'FIELDS.UNITS.MS' }));
    await pickType('string');
    await userEvent.click(screen.getByRole('button', { name: 'FIELDS.CREATE_SUBMIT' }));
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('unit');
  });
});

describe('CreateFieldDialog translated names', () => {
  it('has one row per language besides the default, and sends the filled ones', async () => {
    const onSubmit = open();
    await userEvent.type(
      screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' }),
      'Summary'
    );
    expect(screen.queryByRole('textbox', { name: /English/ })).toBeNull();
    await userEvent.type(screen.getByRole('textbox', { name: /Français/ }), ' Résumé ');
    await userEvent.click(screen.getByRole('button', { name: 'FIELDS.CREATE_SUBMIT' }));
    expect(onSubmit.mock.calls[0][0]).toMatchObject({
      displayName: 'Summary',
      displayNames: { fr: 'Résumé' },
    });
  });

  it('sends no names when no row is filled', async () => {
    const onSubmit = open();
    await userEvent.type(
      screen.getByRole('textbox', { name: 'FIELDS.FIELD_DISPLAY_NAME' }),
      'Summary'
    );
    await userEvent.click(screen.getByRole('button', { name: 'FIELDS.CREATE_SUBMIT' }));
    expect(onSubmit.mock.calls[0][0]).not.toHaveProperty('displayNames');
  });
});
