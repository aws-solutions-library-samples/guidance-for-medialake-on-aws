/**
 * Refusals of a watch that have their own copy (`settings:CONNECTORS.SOURCES.WATCH_REFUSAL`):
 * the Box folder rules, where the root ("All Files", the whole account) overlaps every
 * folder. Any other refusal keeps the server's message.
 */
import { ApiError } from '@/shared/api';

export const WATCH_REFUSAL_KEYS: Readonly<Record<string, string>> = {
  ROOT_WATCHED: 'CONNECTORS.SOURCES.WATCH_REFUSAL.ROOT_WATCHED',
  ROOT_WATCH_OVERLAP: 'CONNECTORS.SOURCES.WATCH_REFUSAL.ROOT_WATCH_OVERLAP',
  FOLDER_OVERLAP: 'CONNECTORS.SOURCES.WATCH_REFUSAL.FOLDER_OVERLAP',
  TOO_MANY_FOLDERS: 'CONNECTORS.SOURCES.WATCH_REFUSAL.TOO_MANY_FOLDERS',
};

/** The message key of a watch refusal by its error code, when it has one. */
export function watchRefusalKey(error: unknown): string | undefined {
  return ApiError.isApiError(error) ? WATCH_REFUSAL_KEYS[error.code] : undefined;
}
