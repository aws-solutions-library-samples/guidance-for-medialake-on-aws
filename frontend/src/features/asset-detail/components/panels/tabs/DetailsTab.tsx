/**
 * DetailsTab — Editable asset metadata.
 *
 * Renders the user-editable metadata (title, description, tags, custom fields)
 * inside a {@link PanelSection}. Inline editing is preserved and gated by
 * per-field permissions. Read-only fields fall back to the lock affordance
 * provided by the underlying field components.
 */

import { memo } from 'react';
import { Pencil } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PanelSection } from '@/shared/components/panel';
import { EditableField } from '../EditableField';
import { TagsEditor } from '../../metadata/TagsEditor';
import { CustomFields } from '../../metadata/CustomFields';
import { isFieldEditable } from '../../../utils/permission-helpers';
import type { EditableMetadata, AssetPermissions } from '../../../types';

export interface DetailsTabProps {
  /** Editable metadata fields */
  editableMetadata: EditableMetadata;
  /** Asset permissions gating inline edit */
  permissions: AssetPermissions;
  /** Called when an editable field changes */
  onMetadataChange: (field: keyof EditableMetadata, value: unknown) => void;
  /** Optional className */
  className?: string;
}

export const DetailsTab = memo(function DetailsTab({
  editableMetadata,
  permissions,
  onMetadataChange,
  className,
}: DetailsTabProps) {
  const { t } = useI18n(['assets', 'common']);

  return (
    <div className={className}>
      <PanelSection
        title={t('METADATA.SECTIONS.ASSET_INFORMATION')}
        icon={<Pencil className="w-4 h-4" />}
        defaultExpanded
        id="details-asset-information"
      >
        <div role="form" aria-label={t('ACCESSIBILITY.EDIT_ASSET_METADATA')}>
          <EditableField
            label={t('LABELS.TITLE')}
            value={editableMetadata.title}
            isEditable={isFieldEditable('title', permissions)}
            onSave={(value) => onMetadataChange('title', value)}
            placeholder={t('PLACEHOLDERS.ENTER_TITLE')}
          />
          <EditableField
            label={t('LABELS.DESCRIPTION')}
            value={editableMetadata.description}
            isEditable={isFieldEditable('description', permissions)}
            inputType="textarea"
            onSave={(value) => onMetadataChange('description', value)}
            placeholder={t('PLACEHOLDERS.ENTER_DESCRIPTION')}
          />
          <TagsEditor
            label={t('DETAIL.TAGS')}
            tags={editableMetadata.tags}
            isEditable={isFieldEditable('tags', permissions)}
            onChange={(tags) => onMetadataChange('tags', tags)}
          />
          <CustomFields
            fields={editableMetadata.customFields}
            isEditable={isFieldEditable('customFields', permissions)}
            onChange={(fields) => onMetadataChange('customFields', fields)}
          />
        </div>
      </PanelSection>
    </div>
  );
});
