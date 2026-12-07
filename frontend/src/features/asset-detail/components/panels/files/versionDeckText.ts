/**
 * The words the version deck shows for a restore error and for each version row, kept
 * apart from the component so they are tested directly.
 */
import { formatDateTime } from '@/shared/utils/format';
import type { RepresentationVersion } from '../../../api/versions';

/**
 * Why a restore request failed. 403: the user may not restore (the button is hidden
 * without `assets:update`, so this is a permission change since the page loaded).
 * 409 RESTORE_IN_PROGRESS: another version of this file is being restored. 409
 * otherwise: the bytes are gone. 422 CONNECTOR_READ_ONLY: the connector cannot write,
 * and its own message says why, so that is surfaced.
 */
export function restoreErrorMessage(error: unknown, t: (key: string) => string): string {
  const e = error as {
    status?: number;
    response?: { status?: number; data?: { code?: string; message?: string } };
    code?: string;
    message?: string;
  };
  const status = e?.status ?? e?.response?.status;
  const code = e?.code ?? e?.response?.data?.code;
  const message = e?.response?.data?.message ?? e?.message;
  if (status === 403) return t('DETAIL.SHELL.FILES.RESTORE_FORBIDDEN');
  if (status === 409 && code === 'RESTORE_ALREADY_CURRENT') {
    return t('DETAIL.SHELL.FILES.RESTORE_ALREADY_CURRENT');
  }
  if (status === 409 && code === 'RESTORE_IN_PROGRESS') {
    return t('DETAIL.SHELL.FILES.RESTORE_IN_PROGRESS');
  }
  if (status === 409) return t('DETAIL.SHELL.FILES.RESTORE_GONE');
  if (status === 422 || code === 'CONNECTOR_READ_ONLY') {
    return message || t('DETAIL.SHELL.FILES.RESTORE_READ_ONLY');
  }
  return t('DETAIL.SHELL.FILES.RESTORE_FAILED');
}

/**
 * What a version row says about itself. Late and imported rows carry English text
 * the backend stored when it recorded them; their flags are translated instead, so
 * the row reads in the user's language. Anything else is a human changelog, or the
 * registration time when there is none.
 */
export function versionNote(
  row: Pick<RepresentationVersion, 'late' | 'imported' | 'changelog' | 'createdAt' | 'updatedAt'>,
  t: (key: string) => string
): string {
  if (row.imported) return t('DETAIL.SHELL.FILES.IMPORTED_CHANGELOG');
  if (row.late) return t('DETAIL.SHELL.FILES.LATE_CHANGELOG');
  return row.changelog || formatDateTime(row.createdAt ?? row.updatedAt);
}
