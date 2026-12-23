/**
 * The body editor renders with its insert menu.
 *
 * Found live on the first deploy: the insert menu's items were passed as the
 * `Menu` primitive's children (the trigger slot), so React Aria threw
 * "<Item> cannot be rendered outside a collection" and the whole prompt page fell
 * into its error boundary. No unit test rendered the editor; this one does.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars?.name ? `${key}:${String(vars.name)}` : key,
  }),
}));

import { BodyEditor } from '../BodyEditor';

describe('BodyEditor', () => {
  it('renders the body and opens the insert menu with one item per variable', async () => {
    const onChange = vi.fn();
    render(
      <BodyEditor
        label="Body"
        value="Describe {{topic}}."
        onChange={onChange}
        variables={[
          { name: 'topic', type: 'text', required: true, description: '' },
          { name: 'frame', type: 'image', required: false, description: '' },
        ]}
        data-testid="prompt-body"
      />
    );
    expect(screen.getByTestId('prompt-body')).toHaveValue('Describe {{topic}}.');

    await userEvent.click(screen.getByRole('button', { name: 'EDITOR.INSERT' }));
    const items = await screen.findAllByRole('menuitem');
    expect(items.map((i) => i.textContent)).toEqual(
      expect.arrayContaining(['EDITOR.INSERT_VARIABLE:topic', 'EDITOR.INSERT_VARIABLE:frame'])
    );
  });
});
