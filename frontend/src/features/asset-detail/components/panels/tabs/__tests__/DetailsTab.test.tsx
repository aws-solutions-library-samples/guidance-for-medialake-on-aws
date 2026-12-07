/**
 * DetailsTab — Component Tests
 *
 * Verifies editable metadata rendering, permission gating (edit vs read-only),
 * and that edits propagate through onMetadataChange.
 */

import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { DetailsTab } from '../DetailsTab';
import type { EditableMetadata, AssetPermissions } from '../../../../types';

const editableMetadata: EditableMetadata = {
  title: 'My Title',
  description: 'My Description',
  tags: ['alpha'],
  customFields: {},
};

const fullPermissions: AssetPermissions = {
  canEdit: true,
  canDelete: true,
  canShare: true,
  canDownload: true,
  editableFields: ['title', 'description', 'tags', 'customFields'],
};

const readOnlyPermissions: AssetPermissions = {
  canEdit: false,
  canDelete: false,
  canShare: false,
  canDownload: true,
  editableFields: [],
};

afterEach(() => {
  cleanup();
});

describe('DetailsTab', () => {
  it('renders the Asset Information section and field values', () => {
    render(
      <DetailsTab
        editableMetadata={editableMetadata}
        permissions={fullPermissions}
        onMetadataChange={vi.fn()}
      />
    );

    expect(screen.getByText('METADATA.SECTIONS.ASSET_INFORMATION')).toBeInTheDocument();
    expect(screen.getByText('My Title')).toBeInTheDocument();
    expect(screen.getByText('My Description')).toBeInTheDocument();
    expect(screen.getByText('alpha')).toBeInTheDocument();
  });

  it('shows read-only affordances when the user cannot edit', () => {
    render(
      <DetailsTab
        editableMetadata={editableMetadata}
        permissions={readOnlyPermissions}
        onMetadataChange={vi.fn()}
      />
    );

    // Title + description render lock affordances when not editable
    expect(screen.getAllByLabelText('ACCESSIBILITY.READ_ONLY_FIELD').length).toBeGreaterThanOrEqual(
      2
    );
    // No tag-add input when read-only
    expect(screen.queryByPlaceholderText('PLACEHOLDERS.ADD_TAG')).not.toBeInTheDocument();
  });

  it('calls onMetadataChange when a tag is added', async () => {
    const user = userEvent.setup();
    const onMetadataChange = vi.fn();
    render(
      <DetailsTab
        editableMetadata={editableMetadata}
        permissions={fullPermissions}
        onMetadataChange={onMetadataChange}
      />
    );

    await user.type(screen.getByPlaceholderText('PLACEHOLDERS.ADD_TAG'), 'beta');
    await user.click(screen.getByRole('button', { name: 'TAGS.ADD' }));

    expect(onMetadataChange).toHaveBeenCalledWith('tags', ['alpha', 'beta']);
  });

  it('exposes an accessible form region', () => {
    render(
      <DetailsTab
        editableMetadata={editableMetadata}
        permissions={fullPermissions}
        onMetadataChange={vi.fn()}
      />
    );

    expect(
      screen.getByRole('form', { name: 'ACCESSIBILITY.EDIT_ASSET_METADATA' })
    ).toBeInTheDocument();
  });
});
