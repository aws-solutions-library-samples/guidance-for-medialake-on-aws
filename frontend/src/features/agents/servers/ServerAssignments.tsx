/**
 * ServerAssignments: the server's agents, over ItemAssignments.
 *
 * A tenant or platform server's tools reach an agent's chats only when the
 * server is assigned to that agent; team and personal servers reach agents that
 * accept user-supplied tools without one.
 */
import { useI18n } from '@/i18n';
import { ItemAssignments } from '../components/ItemAssignments';
import type { McpServer } from './serversApi';

export function ServerAssignments({
  server,
  canManage,
}: {
  server: McpServer;
  canManage: boolean;
}) {
  const { t } = useI18n(['agents']);
  return (
    <ItemAssignments
      itemType="server"
      itemId={server.id}
      ownerScope={server.ownerScope}
      canManage={canManage}
      texts={{
        personal: t('agents:ASSIGN.PERSONAL', {
          defaultValue:
            'Team and personal servers reach the assistants that accept user-supplied tools; no assignment is needed.',
        }),
        help: t('agents:ASSIGN.HELP', {
          defaultValue:
            "The server's tools appear in an assistant's chats once it is assigned to that assistant.",
        }),
        forbidden: t('agents:ASSIGN.FORBIDDEN', {
          defaultValue: "You can't assign this server.",
        }),
      }}
    />
  );
}
