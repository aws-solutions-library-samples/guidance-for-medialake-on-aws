/**
 * Menu, MenuItem & MenuSeparator — RAC wrappers with theme-aware styling.
 *
 * Supports two usage patterns:
 *
 * 1. **Props API** (original):
 *    ```tsx
 *    <Menu menuChildren={<MenuItem>…</MenuItem>}>
 *      <Button>Open</Button>
 *    </Menu>
 *    ```
 *
 * 2. **Compound API** (used via the `Dropdown` alias):
 *    ```tsx
 *    <Dropdown>
 *      <Button>Open</Button>
 *      <Dropdown.Popover>
 *        <Dropdown.Menu aria-label="Actions">
 *          <Dropdown.Section>
 *            <Dropdown.Item id="edit">Edit</Dropdown.Item>
 *          </Dropdown.Section>
 *        </Dropdown.Menu>
 *      </Dropdown.Popover>
 *    </Dropdown>
 *    ```
 */

import {
  MenuTrigger,
  Menu as RACMenu,
  MenuItem as RACMenuItem,
  Popover,
  Separator,
  Section,
  type MenuProps as RACMenuProps,
  type MenuItemProps as RACMenuItemProps,
  type SectionProps,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { Children, isValidElement, type ReactNode, type ReactElement } from 'react';
import { surfaceClasses } from '@/config/surface';

// Types

export interface MenuProps<T extends object> {
  /** Trigger element (usually a Button) */
  children: ReactNode;
  /** Menu items — either a render function with `items` or static children */
  items?: RACMenuProps<T>['items'];
  /** Static menu item children (alternative to items + renderItem) — props API */
  menuChildren?: ReactNode | ((item: T) => ReactNode);
  /** Called when a menu item is activated */
  onAction?: RACMenuProps<T>['onAction'];
  /** Popover placement relative to the trigger */
  placement?: 'bottom' | 'bottom start' | 'bottom end' | 'top' | 'top start' | 'top end';
  /** Additional className for the menu container */
  className?: string;
  /** Controlled open state */
  isOpen?: boolean;
  /** Callback when open state changes */
  onOpenChange?: (isOpen: boolean) => void;
  /** Accessible label for the menu (forwarded to the RAC Menu) */
  'aria-label'?: string;
}

export interface MenuItemProps extends RACMenuItemProps {
  children: ReactNode;
  /** Visual variant. 'danger' renders the item in the error-text color for destructive actions. */
  variant?: 'default' | 'danger';
}

// Class constants

const popoverClasses = clsx(
  surfaceClasses('dropdown'),
  'rounded-xl',
  'p-1',
  'min-w-[8rem]',
  // The named floating tier (index.css `--z-floating`): portals at z:auto lose
  // to fixed positive-z chrome (TopBar z-[15]).
  'z-floating',
  'entering:animate-in entering:fade-in entering:zoom-in-95',
  'exiting:animate-out exiting:fade-out exiting:zoom-out-95'
);

const itemBaseClasses = clsx(
  'relative flex items-center gap-2',
  'px-3 py-2 text-sm rounded-lg',
  'cursor-pointer outline-none',
  'text-[var(--color-text)]',
  'transition-colors duration-150'
);

const separatorClasses = clsx('my-1 mx-2', 'border-t border-[var(--surface-border)]');

const checkSvg = (
  <svg
    aria-hidden="true"
    className="h-4 w-4 text-[var(--color-primary)] shrink-0"
    fill="none"
    stroke="currentColor"
    strokeWidth={2}
    viewBox="0 0 24 24"
  >
    <path d="M5 13l4 4L19 7" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

// MenuItem

export function MenuItem({ children, className, variant, ...props }: MenuItemProps) {
  const isDanger = variant === 'danger';
  return (
    <RACMenuItem
      {...props}
      className={(renderProps) => {
        const { isHovered, isFocusVisible, isDisabled, isSelected } = renderProps;
        const extra = typeof className === 'function' ? className(renderProps) : className;

        return clsx(
          itemBaseClasses,
          isHovered && !isDisabled && 'bg-[var(--surface-bg-hover)]',
          isFocusVisible && 'ring-2 ring-[var(--color-primary)] ring-inset outline-none',
          isDisabled && 'opacity-50 cursor-not-allowed',
          isDanger && 'text-status-error-text',
          // Selection tint (only reachable when the menu has a selectionMode).
          isSelected && 'font-medium',
          extra
        );
      }}
    >
      {({ isSelected, selectionMode }) => (
        <>
          <span className="flex-1 flex items-center gap-2 min-w-0">{children}</span>
          {/* Checkmark for selectable menus — RAC only sets a selectionMode
              when the menu opts in, so plain action menus render unchanged. */}
          {selectionMode !== 'none' && isSelected && checkSvg}
        </>
      )}
    </RACMenuItem>
  );
}

// MenuSeparator

export function MenuSeparator() {
  return <Separator className={separatorClasses} />;
}

// Compound sub-components for Dropdown alias

interface MenuPopoverSubProps {
  children: ReactNode;
  className?: string;
  placement?: 'bottom' | 'bottom start' | 'bottom end' | 'top' | 'top start' | 'top end';
}

/** Popover wrapper — rendered by the parent Menu, not standalone. */
function MenuPopoverSub({ children, className }: MenuPopoverSubProps) {
  return <div className={className}>{children}</div>;
}
MenuPopoverSub.displayName = 'Menu.Popover';

interface MenuMenuSubProps {
  children: ReactNode;
  'aria-label'?: string;
  selectionMode?: 'none' | 'single' | 'multiple';
  selectedKeys?: Iterable<string>;
  onSelectionChange?: (keys: Set<string>) => void;
  onAction?: (key: string | number) => void;
}

/** Inner menu wrapper — rendered by the parent Menu, not standalone. */
function MenuMenuSub({ children }: MenuMenuSubProps) {
  return <>{children}</>;
}
MenuMenuSub.displayName = 'Menu.Menu';

interface MenuSectionSubProps {
  children: ReactNode;
}

/** Section wrapper — rendered by the parent Menu, not standalone. */
function MenuSectionSub({ children }: MenuSectionSubProps) {
  return <>{children}</>;
}
MenuSectionSub.displayName = 'Menu.Section';

/** Item — re-export of MenuItem for compound API. */
function MenuItemSub(props: MenuItemProps) {
  return <MenuItem {...props} />;
}
MenuItemSub.displayName = 'Menu.Item';

// Helpers

function isCompoundChild(child: ReactElement, sub: { displayName?: string }): boolean {
  return (
    child.type === sub || (child.type as { displayName?: string })?.displayName === sub.displayName
  );
}

/**
 * Recursively extract compound children from the Dropdown.Popover > Dropdown.Menu > ... tree.
 * Returns { trigger, popoverClassName, ariaLabel, selectionMode, selectedKeys, onSelectionChange, menuContent, placement }.
 */
function extractCompoundParts(children: ReactNode) {
  let trigger: ReactNode = null;
  let popoverClassName: string | undefined;
  let ariaLabel: string | undefined;
  let selectionMode: 'none' | 'single' | 'multiple' | undefined;
  let selectedKeys: Iterable<string> | undefined;
  let onSelectionChange: ((keys: Set<string>) => void) | undefined;
  let onAction: ((key: string | number) => void) | undefined;
  let menuContent: ReactNode = null;
  let placement: MenuPopoverSubProps['placement'] | undefined;

  Children.forEach(children, (child) => {
    if (!isValidElement(child)) return;

    if (isCompoundChild(child, MenuPopoverSub)) {
      const popoverProps = child.props as MenuPopoverSubProps;
      popoverClassName = popoverProps.className;
      placement = popoverProps.placement;

      // Look inside Popover for Menu.Menu
      Children.forEach(popoverProps.children, (menuChild) => {
        if (!isValidElement(menuChild)) return;

        if (isCompoundChild(menuChild, MenuMenuSub)) {
          const menuProps = menuChild.props as MenuMenuSubProps;
          ariaLabel = menuProps['aria-label'];
          selectionMode = menuProps.selectionMode;
          selectedKeys = menuProps.selectedKeys;
          onSelectionChange = menuProps.onSelectionChange;
          onAction = menuProps.onAction;
          menuContent = menuProps.children;
        }
      });
    } else {
      // Everything else is the trigger
      trigger = trigger ? (
        <>
          {trigger}
          {child}
        </>
      ) : (
        child
      );
    }
  });

  return {
    trigger,
    popoverClassName,
    ariaLabel,
    selectionMode,
    selectedKeys,
    onSelectionChange,
    onAction,
    menuContent,
    placement,
  };
}

/**
 * Process menu content: unwrap Menu.Section markers into RAC Section components,
 * and pass through Menu.Item / other elements directly.
 */
function processMenuContent(content: ReactNode): ReactNode {
  const result: ReactNode[] = [];

  Children.forEach(content, (child) => {
    if (!isValidElement(child)) {
      result.push(child);
      return;
    }

    if (isCompoundChild(child, MenuSectionSub)) {
      const sectionProps = child.props as SectionProps<object>;
      result.push(
        <Section key={result.length} {...sectionProps}>
          {sectionProps.children}
        </Section>
      );
    } else {
      result.push(child);
    }
  });

  return result;
}

// Menu (root)

function MenuRoot<T extends object>({
  children,
  items,
  menuChildren,
  onAction,
  placement = 'bottom start',
  className,
  isOpen,
  onOpenChange,
  'aria-label': ariaLabel,
}: MenuProps<T>) {
  // Detect compound usage: look for Menu.Popover among children
  let hasCompound = false;
  Children.forEach(children, (child) => {
    if (isValidElement(child) && isCompoundChild(child, MenuPopoverSub)) {
      hasCompound = true;
    }
  });

  if (hasCompound) {
    // Compound API path
    const parts = extractCompoundParts(children);
    const resolvedPlacement = parts.placement ?? placement;
    const processedContent = processMenuContent(parts.menuContent);

    const racMenuProps: Record<string, unknown> = {};
    if (parts.selectionMode) racMenuProps.selectionMode = parts.selectionMode;
    if (parts.selectedKeys) racMenuProps.selectedKeys = parts.selectedKeys;
    if (parts.onSelectionChange) racMenuProps.onSelectionChange = parts.onSelectionChange;
    // Menu.Menu-level onAction wins; fall back to the root-level prop so the
    // documented `<Menu onAction={…}>` API also works with the compound path.
    const resolvedOnAction = parts.onAction ?? onAction;
    if (resolvedOnAction) racMenuProps.onAction = resolvedOnAction;

    return (
      <MenuTrigger isOpen={isOpen} onOpenChange={onOpenChange}>
        {parts.trigger}
        <Popover
          placement={resolvedPlacement}
          className={clsx(popoverClasses, parts.popoverClassName, className)}
        >
          <RACMenu aria-label={parts.ariaLabel} className="outline-none" {...racMenuProps}>
            {processedContent}
          </RACMenu>
        </Popover>
      </MenuTrigger>
    );
  }

  // Props API path (original)
  return (
    <MenuTrigger isOpen={isOpen} onOpenChange={onOpenChange}>
      {children}
      <Popover placement={placement} className={clsx(popoverClasses, className)}>
        <RACMenu items={items} onAction={onAction} aria-label={ariaLabel} className="outline-none">
          {menuChildren as RACMenuProps<T>['children']}
        </RACMenu>
      </Popover>
    </MenuTrigger>
  );
}

// Attach sub-components for compound API

export const Menu = Object.assign(MenuRoot, {
  Popover: MenuPopoverSub,
  Menu: MenuMenuSub,
  Section: MenuSectionSub,
  Item: MenuItemSub,
});
