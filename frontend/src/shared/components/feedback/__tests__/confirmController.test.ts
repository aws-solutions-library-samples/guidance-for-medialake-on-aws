import { describe, expect, it, vi } from 'vitest';

const enqueueDialog = vi.fn();
vi.mock('../confirmStore', () => ({ enqueueDialog: (r: unknown) => enqueueDialog(r) }));

import { prompt } from '../confirmController';

describe('prompt', () => {
  it('passes a danger tone through, so a destructive prompt gets a red button', () => {
    void prompt({ title: 'Delete', tone: 'danger' });
    expect(enqueueDialog.mock.calls[0][0]).toMatchObject({ kind: 'prompt', tone: 'danger' });
  });

  it('defaults to the normal tone', () => {
    void prompt({ title: 'Rename' });
    expect(enqueueDialog.mock.calls[1][0]).toMatchObject({ kind: 'prompt', tone: 'default' });
  });
});
