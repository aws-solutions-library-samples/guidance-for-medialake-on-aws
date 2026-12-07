import { describe, expect, it } from 'vitest';
import { trashConfirmOptions, trashedMessage } from '../trashConfirm';

const t = (key: string, values?: Record<string, unknown>) =>
  values ? `${key}|${JSON.stringify(values)}` : key;

describe('trashConfirmOptions', () => {
  it('names the entity and says what the button does', () => {
    const options = trashConfirmOptions(t, '  Ana Ruiz ', 30);
    expect(options.title).toBe('DELETE.TITLE|{"name":"Ana Ruiz"}');
    expect(options.message).toBe('DELETE.CONFIRM|{"days":30}');
    expect(options.confirmLabel).toBe('DELETE.ACTION');
    expect(options.tone).toBe('danger');
  });

  it('falls back to a generic title when no name is known', () => {
    expect(trashConfirmOptions(t, undefined, 30).title).toBe('DELETE.TITLE_UNNAMED');
    expect(trashConfirmOptions(t, '   ', 30).title).toBe('DELETE.TITLE_UNNAMED');
  });
});

describe('trashedMessage', () => {
  it('names the entity when known', () => {
    expect(trashedMessage(t, 'Ana')).toBe('DELETE.SUCCESS_NAMED|{"name":"Ana"}');
    expect(trashedMessage(t, undefined)).toBe('DELETE.SUCCESS');
  });
});
