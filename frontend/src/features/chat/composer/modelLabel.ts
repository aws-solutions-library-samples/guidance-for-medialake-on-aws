/**
 * Which model the chip names. The order is the one run start resolves:
 * the chat's last resolved model, the session's choice, the user's
 * saved default when it is still offered, then the agent's default. So before
 * a chat's first turn the chip shows the user's saved default.
 */
export interface ChatModelOptions {
  defaultModelProfileId: string;
  userDefaultModelProfileId?: string | null;
  models: Array<{ modelProfileId: string; displayName: string; modalities?: string[] }>;
}

export function chipModelId(
  options: ChatModelOptions | undefined,
  lastResolved?: string | null,
  sessionSelected?: string | null
): string | undefined {
  if (lastResolved) return lastResolved;
  if (sessionSelected) return sessionSelected;
  if (!options) return undefined;
  const offered = new Set(options.models.map((m) => m.modelProfileId));
  if (options.userDefaultModelProfileId && offered.has(options.userDefaultModelProfileId)) {
    return options.userDefaultModelProfileId;
  }
  return options.defaultModelProfileId;
}

export function chipLabel(
  options: ChatModelOptions | undefined,
  lastResolved?: string | null,
  sessionSelected?: string | null
): string {
  const id = chipModelId(options, lastResolved, sessionSelected);
  if (!id) return '';
  return options?.models.find((m) => m.modelProfileId === id)?.displayName ?? id;
}

/**
 * Why the composer takes no message, or undefined when it does. Only a
 * loaded options answer that lists no model blocks it: while the options load,
 * the composer stays usable, and run start answers for itself.
 */
export function composerBlockedReason(
  options: ChatModelOptions | undefined,
  t: (key: string, options?: { defaultValue?: string }) => string
): string | undefined {
  if (!options || options.models.length > 0) return undefined;
  return t('chat:COMPOSER.NO_MODEL', {
    defaultValue: 'No model is available for this assistant. Ask an admin to allow one.',
  });
}
