/**
 * ComboBox with search-driven items: the list must stay open while the search has
 * no answer yet, and show the answer when it arrives (found clicking the Upscale
 * asset picker on dev17: typing closed the list and the results never showed).
 */
import { describe, it, expect, afterEach } from 'vitest';
import { useState } from 'react';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ComboBox, ComboBoxItem } from '../ComboBox';

type Item = { id: string; name: string };
const ANSWER: Item[] = [{ id: 'a', name: 'upscale-test-hopper.png' }];

function SearchPicker({
  items,
  allowsEmptyCollection,
}: {
  items: Item[];
  allowsEmptyCollection: boolean;
}) {
  const [query, setQuery] = useState('');
  return (
    <ComboBox
      label="Asset"
      items={items}
      inputValue={query}
      onInputChange={setQuery}
      allowsEmptyCollection={allowsEmptyCollection}
      emptyLabel="No matching assets yet"
    >
      {(item) => <ComboBoxItem id={item.id}>{item.name}</ComboBoxItem>}
    </ComboBox>
  );
}

afterEach(cleanup);

describe('ComboBox allowsEmptyCollection', () => {
  it('stays open while empty and shows results that arrive later', async () => {
    const { rerender } = render(<SearchPicker items={[]} allowsEmptyCollection />);
    await userEvent.type(screen.getByRole('combobox'), 'upscale');
    expect(screen.getByText('No matching assets yet')).toBeTruthy();
    rerender(<SearchPicker items={ANSWER} allowsEmptyCollection />);
    expect(await screen.findByRole('option', { name: 'upscale-test-hopper.png' })).toBeTruthy();
  });

  it('without it, the list is closed after typing into an empty collection', async () => {
    const { rerender } = render(<SearchPicker items={[]} allowsEmptyCollection={false} />);
    await userEvent.type(screen.getByRole('combobox'), 'upscale');
    rerender(<SearchPicker items={ANSWER} allowsEmptyCollection={false} />);
    expect(screen.queryByRole('option')).toBeNull();
  });
});
