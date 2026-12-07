import React, { useState, useRef, useEffect, useCallback } from 'react';
import { createPortal } from 'react-dom';
import { useFloating, offset, flip, shift, autoUpdate } from '@floating-ui/react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { ChevronDown as ChevronDownIcon } from 'lucide-react';
import { clsx } from 'clsx';

export interface DropdownItem {
  key: string;
  label: string;
  icon?: React.ReactNode;
  description?: string;
  disabled?: boolean;
}

export interface ControlDropdownProps {
  /** Icon to display in the trigger button */
  icon: React.ReactNode;
  /** Optional label for the trigger button */
  label?: string;
  /** Array of dropdown items */
  items: DropdownItem[];
  /** Currently selected item key */
  selectedKey?: string;
  /** Callback when an item is selected */
  onSelect: (key: string) => void;
  /** Dropdown placement */
  placement?: 'bottom' | 'bottom-start' | 'bottom-end';
  /** Additional CSS classes */
  className?: string;
  /** Accessibility label */
  'aria-label': string;
}

/**
 * ControlDropdown - Generic dropdown component for control bars
 *
 * @example
 * <ControlDropdown
 *   icon={<SortIcon />}
 *   label="Sort"
 *   items={[
 *     { key: 'name', label: 'Name' },
 *     { key: 'date', label: 'Date' },
 *   ]}
 *   selectedKey="name"
 *   onSelect={(key) => logger.debug(key)}
 *   aria-label="Sort options"
 * />
 */
export function ControlDropdown({
  icon,
  label,
  items,
  selectedKey,
  onSelect,
  placement = 'bottom',
  className,
  'aria-label': ariaLabel,
}: ControlDropdownProps) {
  const [isOpen, setIsOpen] = useState(false);
  const [focusedIndex, setFocusedIndex] = useState(-1);
  const containerRef = useRef<HTMLDivElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  // Portal + floating positioning: ancestors using backdrop-filter (glass
  // surfaces) create containing blocks/stacking contexts that trap absolutely
  // positioned children — sibling glass panels could paint over the menu
  // regardless of z-index. Rendering through a body-level portal (the same
  // approach RAC Dialog/Tooltip use) escapes the trapped context entirely.
  const {
    // floating-ui's setters are stable callbacks, not refs — destructure them
    // at the hook boundary so the React Compiler's ref-access rule doesn't
    // mistake `refs.setReference` in JSX for a render-time ref read.
    refs: { setReference, setFloating },
    floatingStyles,
  } = useFloating({
    placement,
    open: isOpen,
    middleware: [offset(8), flip(), shift({ padding: 8 })],
    whileElementsMounted: autoUpdate,
    // Let framer-motion own `transform` for the y-slide animation
    transform: false,
  });

  // Close dropdown when clicking outside (menu is portaled, so check both)
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      const target = event.target as Node;
      if (
        containerRef.current &&
        !containerRef.current.contains(target) &&
        !(menuRef.current && menuRef.current.contains(target))
      ) {
        setIsOpen(false);
        setFocusedIndex(-1);
      }
    };

    if (isOpen) {
      document.addEventListener('mousedown', handleClickOutside);
    }

    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
    };
  }, [isOpen]);

  // Handle keyboard navigation
  const handleKeyDown = useCallback(
    (event: React.KeyboardEvent) => {
      if (!isOpen) {
        if (event.key === 'Enter' || event.key === ' ' || event.key === 'ArrowDown') {
          event.preventDefault();
          setIsOpen(true);
          setFocusedIndex(0);
        }
        return;
      }

      switch (event.key) {
        case 'Escape':
          event.preventDefault();
          setIsOpen(false);
          setFocusedIndex(-1);
          break;
        case 'ArrowDown':
          event.preventDefault();
          setFocusedIndex((prev) => {
            const nextIndex = prev + 1;
            // Skip disabled items
            let index = nextIndex;
            while (index < items.length && items[index]?.disabled) {
              index++;
            }
            return index < items.length ? index : prev;
          });
          break;
        case 'ArrowUp':
          event.preventDefault();
          setFocusedIndex((prev) => {
            const nextIndex = prev - 1;
            // Skip disabled items
            let index = nextIndex;
            while (index >= 0 && items[index]?.disabled) {
              index--;
            }
            return index >= 0 ? index : prev;
          });
          break;
        case 'Enter':
        case ' ':
          event.preventDefault();
          if (focusedIndex >= 0 && focusedIndex < items.length && !items[focusedIndex].disabled) {
            onSelect(items[focusedIndex].key);
            setIsOpen(false);
            setFocusedIndex(-1);
          }
          break;
        case 'Home':
          event.preventDefault();
          setFocusedIndex(0);
          break;
        case 'End':
          event.preventDefault();
          setFocusedIndex(items.length - 1);
          break;
      }
    },
    [isOpen, items, focusedIndex, onSelect]
  );

  const handleItemClick = (item: DropdownItem) => {
    if (item.disabled) return;
    onSelect(item.key);
    setIsOpen(false);
    setFocusedIndex(-1);
  };

  const toggleDropdown = () => {
    setIsOpen((prev) => !prev);
    if (!isOpen) {
      setFocusedIndex(0);
    }
  };

  return (
    <div
      ref={containerRef}
      className={clsx('relative inline-block', className)}
      onKeyDown={handleKeyDown}
    >
      {/* Trigger Button */}
      <button
        type="button"
        ref={setReference}
        onClick={toggleDropdown}
        aria-label={ariaLabel}
        aria-expanded={isOpen}
        aria-haspopup="listbox"
        className={clsx(
          'flex items-center gap-2 px-3 py-2 rounded-lg',
          'bg-[var(--surface-bg)] border border-[var(--surface-border)] surface-backdrop',
          'text-text text-sm font-medium',
          'hover:bg-primary/10 transition-colors duration-200',
          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
          isOpen && 'bg-primary/10'
        )}
        data-testid="dropdown-trigger"
      >
        <span className="w-4 h-4">{icon}</span>
        {label && <span>{label}</span>}
        <ChevronDownIcon
          className={clsx('w-4 h-4 transition-transform duration-200', isOpen && 'rotate-180')}
        />
      </button>

      {/* Dropdown Menu — body-level portal, positioned by floating-ui */}
      {createPortal(
        <AnimatePresence>
          {isOpen && (
            <motion.div
              ref={(node) => {
                menuRef.current = node;
                setFloating(node);
              }}
              style={floatingStyles}
              initial={{ opacity: 0, y: -8 }}
              animate={{ opacity: 1, y: 0 }}
              exit={{ opacity: 0, y: -8 }}
              transition={{ duration: 0.15 }}
              className={clsx(
                'z-50 min-w-[180px] py-1',
                'bg-[var(--surface-bg)] border border-[var(--surface-border)] rounded-lg shadow-lg surface-backdrop surface-noise'
              )}
              role="listbox"
              aria-label={ariaLabel}
              data-testid="dropdown-menu"
              onKeyDown={handleKeyDown}
            >
              {items.map((item, index) => (
                <button
                  key={item.key}
                  type="button"
                  onClick={() => handleItemClick(item)}
                  disabled={item.disabled}
                  role="option"
                  aria-selected={selectedKey === item.key}
                  className={clsx(
                    'w-full flex items-center gap-3 px-3 py-2 text-left text-sm',
                    'transition-colors duration-150',
                    item.disabled
                      ? 'text-text-secondary/50 cursor-not-allowed'
                      : 'text-text hover:bg-primary/10',
                    selectedKey === item.key && 'bg-primary/20 text-primary',
                    focusedIndex === index && 'bg-primary/10'
                  )}
                  data-testid={`dropdown-item-${item.key}`}
                >
                  {item.icon && <span className="w-4 h-4 flex-shrink-0">{item.icon}</span>}
                  <div className="flex-1">
                    <div>{item.label}</div>
                    {item.description && (
                      <div className="text-xs text-text-secondary">{item.description}</div>
                    )}
                  </div>
                  {selectedKey === item.key && (
                    // eslint-disable-next-line i18next/no-literal-string
                    <span className="text-primary" aria-hidden="true">
                      ✓
                    </span>
                  )}
                </button>
              ))}
            </motion.div>
          )}
        </AnimatePresence>,
        document.body
      )}
    </div>
  );
}

export default ControlDropdown;
