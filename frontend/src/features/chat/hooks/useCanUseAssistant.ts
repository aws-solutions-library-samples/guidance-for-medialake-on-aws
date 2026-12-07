import { usePermission } from '@/authorization';

/**
 * Whether the signed-in user may use the AI Assistant at all.
 *
 * The assistant's bootstrap lists agents (`GET agents`, agents:read) and its conversations
 * live under `agents/sessions` (agents:invoke). Without both, every call is a 403: mounting
 * the assistant for such a user logged a FORBIDDEN on every page load and offered an entry
 * point that could not work. The shell mounts the assistant, and the top bar shows its
 * button, only when this is true.
 */
export function useCanUseAssistant(): boolean {
  const { can } = usePermission();
  return can('read', 'Agent') && can('invoke', 'Agent');
}
