/** The Search page's "Create collection rule" action: a button that opens the dialog. */

import { useState } from 'react';
import { Sparkles } from 'lucide-react';
import { PermissionGate } from '@/authorization';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { CreateRuleFromSearchDialog } from './CreateRuleFromSearchDialog';

export function CreateRuleFromSearchButton() {
  const { t } = useI18n(['collections', 'common']);
  const [isOpen, setIsOpen] = useState(false);
  return (
    <PermissionGate action="update" subject="Collection">
      <Button
        variant="ghost"
        size="sm"
        onPress={() => setIsOpen(true)}
        data-testid="create-collection-rule"
      >
        <Sparkles className="mr-1 h-4 w-4" aria-hidden="true" />
        {t('RULES.FROM_SEARCH.BUTTON')}
      </Button>
      <CreateRuleFromSearchDialog isOpen={isOpen} onClose={() => setIsOpen(false)} />
    </PermissionGate>
  );
}
