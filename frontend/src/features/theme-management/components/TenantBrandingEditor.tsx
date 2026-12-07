/**
 * TenantBrandingEditor — Upload and manage tenant branding assets.
 *
 * Handles favicon, small logo, and full logo uploads with client-side validation
 * (type, size, dimensions), EXIF stripping via canvas re-encoding, and previews.
 *
 * Persisting the images (S3 upload) is stubbed — see `uploadBrandingAsset`.
 */

import { useState, useCallback, useEffect, useRef } from 'react';
import { useI18n } from '@/i18n';
import { Button, Input, Surface } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import type { TenantBranding } from '@/config/theme-types';
import {
  validateBrandingFile,
  BRANDING_CONSTRAINTS,
  type BrandingAssetType,
  type BrandingValidationResult,
} from '../utils/branding-validation';

// Types

export interface TenantBrandingEditorProps {
  branding: TenantBranding;
  onSave: (branding: Partial<TenantBranding>) => void;
}

interface AssetState {
  file: File | null;
  previewUrl: string | null;
  error: string | null;
  strippedBlob: Blob | null;
}

// Helpers

/**
 * Load image dimensions from a File object.
 * Returns null for SVGs (no intrinsic bitmap dimensions to validate).
 */
function loadImageDimensions(file: File): Promise<{ width: number; height: number } | null> {
  if (file.type === 'image/svg+xml') return Promise.resolve(null);

  return new Promise((resolve) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      resolve({ width: img.naturalWidth, height: img.naturalHeight });
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(null);
    };
    img.src = url;
  });
}

/**
 * Strip EXIF metadata by re-encoding through a canvas.
 * SVGs and ICOs are returned as-is (no EXIF data).
 */
async function stripExifMetadata(file: File): Promise<Blob> {
  if (
    file.type === 'image/svg+xml' ||
    file.type === 'image/x-icon' ||
    file.type === 'image/vnd.microsoft.icon'
  ) {
    return file;
  }

  return new Promise((resolve, reject) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      URL.revokeObjectURL(url);
      const canvas = document.createElement('canvas');
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      const ctx = canvas.getContext('2d');
      if (!ctx) {
        resolve(file);
        return;
      }
      ctx.drawImage(img, 0, 0);
      canvas.toBlob(
        (blob) => {
          if (blob) {
            resolve(blob);
          } else {
            resolve(file);
          }
        },
        file.type,
        1.0
      );
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      reject(new Error('Failed to load image for EXIF stripping'));
    };
    img.src = url;
  });
}

/**
 * Map a validation error code to a localized message.
 */
function getValidationMessage(
  t: (key: string, params?: Record<string, unknown>) => string,
  result: BrandingValidationResult
): string | null {
  if (result.valid || !result.error) return null;

  const { code, params } = result.error;
  switch (code) {
    case 'INVALID_TYPE':
      return t('TENANT_BRANDING.ERROR_INVALID_FORMAT', params);
    case 'FILE_TOO_LARGE':
      return t('TENANT_BRANDING.ERROR_FILE_TOO_LARGE', params);
    case 'DIMENSIONS_EXCEEDED':
      return t('TENANT_BRANDING.ERROR_DIMENSIONS_EXCEEDED', params);
    case 'DIMENSIONS_TOO_SMALL':
      return t('TENANT_BRANDING.ERROR_DIMENSIONS_TOO_SMALL', params);
    case 'NOT_SQUARE':
      return t('TENANT_BRANDING.ERROR_NOT_SQUARE', params);
    default:
      return null;
  }
}

// Sub-components

interface AssetUploadSectionProps {
  assetType: BrandingAssetType;
  label: string;
  description: string;
  currentUrl: string | null;
  altText: string;
  onAltTextChange: (value: string) => void;
  assetState: AssetState;
  onFileSelect: (assetType: BrandingAssetType, file: File) => void;
  t: (key: string, params?: Record<string, unknown>) => string;
}

function AssetUploadSection({
  assetType,
  label,
  description,
  currentUrl,
  altText,
  onAltTextChange,
  assetState,
  onFileSelect,
  t,
}: AssetUploadSectionProps) {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const constraints = BRANDING_CONSTRAINTS[assetType];

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      onFileSelect(assetType, file);
    }
    // Reset input so the same file can be re-selected
    if (fileInputRef.current) {
      fileInputRef.current.value = '';
    }
  };

  const previewSrc = assetState.previewUrl ?? currentUrl;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-start justify-between">
        <div>
          <p className="text-sm font-medium text-[var(--color-text)]">{label}</p>
          <p className="text-xs text-[var(--color-text-secondary)]">{description}</p>
        </div>
      </div>

      <div className="flex items-center gap-4">
        {/* Preview */}
        <div className="flex-shrink-0 w-16 h-16 rounded-lg border border-[var(--surface-border)] bg-[var(--surface-bg)] flex items-center justify-center overflow-hidden">
          {previewSrc ? (
            <img
              src={previewSrc}
              alt={altText || label}
              className="max-w-full max-h-full object-contain"
            />
          ) : (
            <span className="text-xs text-[var(--color-text-secondary)]">
              {t('TENANT_BRANDING.NO_PREVIEW')}
            </span>
          )}
        </div>

        {/* Upload button + hidden input */}
        <div className="flex flex-col gap-1">
          <input
            ref={fileInputRef}
            type="file"
            accept={constraints.allowedExtensions.join(',')}
            onChange={handleFileChange}
            className="hidden"
            aria-label={`${t('TENANT_BRANDING.UPLOAD')} ${label}`}
          />
          <Button variant="outline" size="sm" onPress={() => fileInputRef.current?.click()}>
            {t('TENANT_BRANDING.UPLOAD')}
          </Button>
          <span className="text-xs text-[var(--color-text-secondary)]">
            {constraints.allowedExtensions.join(', ')} ·{' '}
            {t('TENANT_BRANDING.MAX_SIZE', { size: constraints.maxSizeLabel })}
          </span>
        </div>
      </div>

      {/* Error message */}
      {assetState.error && (
        <p className="text-xs text-danger" role="alert">
          {assetState.error}
        </p>
      )}

      {/* Picked but not persistable yet — see uploadBrandingAsset. */}
      {assetState.previewUrl && (
        <p className="text-xs text-[var(--color-text-secondary)]" data-testid="upload-pending">
          {t('TENANT_BRANDING.UPLOAD_PENDING')}
        </p>
      )}

      {/* Alt text */}
      <Input
        label={t('TENANT_BRANDING.ALT_TEXT')}
        size="sm"
        value={altText}
        onChange={onAltTextChange}
        placeholder={t('TENANT_BRANDING.ALT_TEXT_PLACEHOLDER')}
      />
    </div>
  );
}

// Main component

const INITIAL_ASSET_STATE: AssetState = {
  file: null,
  previewUrl: null,
  error: null,
  strippedBlob: null,
};

/**
 * Persist a picked branding asset and return its stored URL.
 *
 * STUB: branding images are meant to be stored in S3 (the managed Display
 * bucket, served from `/media/display/*`), but no upload endpoint exists yet.
 * Until it does this resolves `null` and the asset is not saved. It must never
 * fall back to the local `blob:` preview URL: that URL is only valid in this
 * tab and would be persisted to the org theme policy as a broken link.
 */
async function uploadBrandingAsset(
  assetType: BrandingAssetType,
  blob: Blob
): Promise<string | null> {
  logger.debug('[TenantBrandingEditor] Branding upload not implemented; asset not persisted', {
    assetType,
    sizeBytes: blob.size,
  });
  return null;
}

/**
 * Revoke a preview object URL when it is replaced or the editor unmounts.
 * Each pick mints a new blob URL; without this every re-pick (and unmount)
 * pinned the decoded image in memory for the life of the document.
 */
function useRevokeOnChange(url: string | null) {
  useEffect(() => {
    if (!url) return;
    return () => URL.revokeObjectURL(url);
  }, [url]);
}

export function TenantBrandingEditor({ branding, onSave }: TenantBrandingEditorProps) {
  const { t } = useI18n('settings');

  // Local state for pending uploads
  const [favicon, setFavicon] = useState<AssetState>(INITIAL_ASSET_STATE);
  const [smallLogo, setSmallLogo] = useState<AssetState>(INITIAL_ASSET_STATE);
  const [fullLogo, setFullLogo] = useState<AssetState>(INITIAL_ASSET_STATE);

  useRevokeOnChange(favicon.previewUrl);
  useRevokeOnChange(smallLogo.previewUrl);
  useRevokeOnChange(fullLogo.previewUrl);

  // Latest pick per asset. File processing is async (dimension load, EXIF
  // re-encode), so two quick picks can finish out of order; only the most
  // recent one may write state.
  const pickSeq = useRef<Record<BrandingAssetType, number>>({
    favicon: 0,
    smallLogo: 0,
    fullLogo: 0,
  });

  // Alt text and display name
  const [faviconAlt, setFaviconAlt] = useState(branding.logoAltText ?? '');
  const [smallLogoAlt, setSmallLogoAlt] = useState(branding.logoAltText ?? '');
  const [fullLogoAlt, setFullLogoAlt] = useState(branding.logoAltText ?? '');
  const [orgDisplayName, setOrgDisplayName] = useState(branding.orgDisplayName ?? '');

  const [isSaving, setIsSaving] = useState(false);

  const assetStateMap: Record<BrandingAssetType, AssetState> = {
    favicon,
    smallLogo,
    fullLogo,
  };

  const setterMap: Record<BrandingAssetType, React.Dispatch<React.SetStateAction<AssetState>>> = {
    favicon: setFavicon,
    smallLogo: setSmallLogo,
    fullLogo: setFullLogo,
  };

  const handleFileSelect = useCallback(
    async (assetType: BrandingAssetType, file: File) => {
      const setter = setterMap[assetType];
      const seq = ++pickSeq.current[assetType];
      const isCurrent = () => pickSeq.current[assetType] === seq;

      // 1. Validate type + size
      const typeAndSizeResult = validateBrandingFile(assetType, file);
      if (!typeAndSizeResult.valid) {
        const msg = getValidationMessage(t, typeAndSizeResult);
        setter({ file: null, previewUrl: null, error: msg, strippedBlob: null });
        return;
      }

      // 2. Load dimensions and validate
      const dimensions = await loadImageDimensions(file);
      if (!isCurrent()) return;
      if (dimensions) {
        const dimResult = validateBrandingFile(assetType, file, dimensions);
        if (!dimResult.valid) {
          const msg = getValidationMessage(t, dimResult);
          setter({ file: null, previewUrl: null, error: msg, strippedBlob: null });
          return;
        }
      }

      // 3. Strip EXIF metadata
      try {
        const strippedBlob = await stripExifMetadata(file);
        if (!isCurrent()) return;
        const previewUrl = URL.createObjectURL(strippedBlob);
        setter({ file, previewUrl, error: null, strippedBlob });
      } catch (err) {
        if (!isCurrent()) return;
        logger.error('[TenantBrandingEditor] EXIF stripping failed', { error: err });
        // Fall back to original file
        const previewUrl = URL.createObjectURL(file);
        setter({ file, previewUrl, error: null, strippedBlob: null });
      }
    },
    [t]
  );

  const handleSave = useCallback(async () => {
    setIsSaving(true);
    try {
      // Persist each picked asset and send only the URLs it was stored at. The
      // upload is a stub (see uploadBrandingAsset), so today no image URL is
      // sent and the existing ones are left untouched — never the blob: preview.
      const uploaded: Partial<Record<BrandingAssetType, string>> = {};
      for (const [assetType, state] of [
        ['favicon', favicon],
        ['smallLogo', smallLogo],
        ['fullLogo', fullLogo],
      ] as const) {
        const blob = state.strippedBlob ?? state.file;
        if (!blob) continue;
        const url = await uploadBrandingAsset(assetType, blob);
        if (url) uploaded[assetType] = url;
      }

      const updates: Partial<TenantBranding> = {
        ...(uploaded.favicon ? { faviconUrl: uploaded.favicon } : {}),
        ...(uploaded.smallLogo ? { smallLogoUrl: uploaded.smallLogo } : {}),
        ...(uploaded.fullLogo ? { fullLogoUrl: uploaded.fullLogo } : {}),
        logoAltText: faviconAlt || smallLogoAlt || fullLogoAlt,
        orgDisplayName,
      };

      onSave(updates);
    } catch (err) {
      logger.error('[TenantBrandingEditor] Save failed', { error: err });
    } finally {
      setIsSaving(false);
    }
  }, [favicon, smallLogo, fullLogo, faviconAlt, smallLogoAlt, fullLogoAlt, orgDisplayName, onSave]);

  return (
    <Surface variant="card">
      <Surface.Header>
        <h3 className="text-base font-semibold text-[var(--color-text)]">
          {t('TENANT_BRANDING.TITLE')}
        </h3>
        <p className="text-sm text-[var(--color-text-secondary)] mt-0.5">
          {t('TENANT_BRANDING.DESCRIPTION')}
        </p>
      </Surface.Header>

      <Surface.Body className="flex flex-col gap-6">
        {/* Favicon */}
        <AssetUploadSection
          assetType="favicon"
          label={t('TENANT_BRANDING.FAVICON_LABEL')}
          description={t('TENANT_BRANDING.FAVICON_DESC')}
          currentUrl={branding.faviconUrl}
          altText={faviconAlt}
          onAltTextChange={setFaviconAlt}
          assetState={assetStateMap.favicon}
          onFileSelect={handleFileSelect}
          t={t}
        />

        {/* Small Logo */}
        <AssetUploadSection
          assetType="smallLogo"
          label={t('TENANT_BRANDING.SMALL_LOGO_LABEL')}
          description={t('TENANT_BRANDING.SMALL_LOGO_DESC')}
          currentUrl={branding.smallLogoUrl}
          altText={smallLogoAlt}
          onAltTextChange={setSmallLogoAlt}
          assetState={assetStateMap.smallLogo}
          onFileSelect={handleFileSelect}
          t={t}
        />

        {/* Full Logo */}
        <AssetUploadSection
          assetType="fullLogo"
          label={t('TENANT_BRANDING.FULL_LOGO_LABEL')}
          description={t('TENANT_BRANDING.FULL_LOGO_DESC')}
          currentUrl={branding.fullLogoUrl}
          altText={fullLogoAlt}
          onAltTextChange={setFullLogoAlt}
          assetState={assetStateMap.fullLogo}
          onFileSelect={handleFileSelect}
          t={t}
        />

        {/* Org Display Name */}
        <Input
          label={t('TENANT_BRANDING.ORG_DISPLAY_NAME')}
          value={orgDisplayName}
          onChange={setOrgDisplayName}
          placeholder={t('TENANT_BRANDING.ORG_DISPLAY_NAME_PLACEHOLDER')}
        />
      </Surface.Body>

      <Surface.Footer className="flex justify-end">
        <Button variant="primary" onPress={handleSave} isDisabled={isSaving}>
          {isSaving ? t('TENANT_BRANDING.SAVING') : t('TENANT_BRANDING.SAVE')}
        </Button>
      </Surface.Footer>
    </Surface>
  );
}
