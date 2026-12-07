/**
 * UI Component Barrel File Unit Tests
 *
 * Tests that the barrel file correctly re-exports all UI components
 * from the RAC-based primitives.
 */

import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
  Button,
  Surface,
  Tooltip,
  Chip,
  Switch,
  Dialog,
  Card,
  Modal,
  Drawer,
  Dropdown,
} from '../design-system';

describe('Barrel file component exports', () => {
  it('exports Button from primitives', () => {
    expect(Button).toBeDefined();
  });

  it('exports Surface from primitives', () => {
    expect(Surface).toBeDefined();
  });

  it('exports Tooltip from primitives', () => {
    expect(Tooltip).toBeDefined();
  });

  it('exports Chip from primitives', () => {
    expect(Chip).toBeDefined();
  });

  it('exports Dialog from primitives', () => {
    expect(Dialog).toBeDefined();
  });

  it('exports Switch from primitives', () => {
    expect(Switch).toBeDefined();
  });

  it('aliases Card to Surface', () => {
    expect(Card).toBe(Surface);
  });

  it('aliases Modal to Dialog', () => {
    expect(Modal).toBe(Dialog);
  });

  it('aliases Drawer to Dialog', () => {
    expect(Drawer).toBe(Dialog);
  });

  it('exports Dropdown (Menu alias)', () => {
    expect(Dropdown).toBeDefined();
  });
});

describe('Button', () => {
  it('renders with text content', () => {
    render(<Button>Click me</Button>);
    const button = screen.getByRole('button', { name: /click me/i });
    expect(button).toBeInTheDocument();
  });

  it('supports size prop', () => {
    render(
      <Button size="sm" data-testid="small-btn">
        <span>Small</span>
      </Button>
    );
    const button = screen.getByTestId('small-btn');
    expect(button).toBeInTheDocument();
  });
});

describe('Surface (Card)', () => {
  it('renders with children', () => {
    render(
      <Surface data-testid="surface">
        <div>Card content</div>
      </Surface>
    );
    const card = screen.getByTestId('surface');
    expect(card).toBeInTheDocument();
  });

  it('renders children correctly', () => {
    render(
      <Surface>
        <div>Test content</div>
      </Surface>
    );
    expect(screen.getByText('Test content')).toBeInTheDocument();
  });
});

describe('Chip', () => {
  it('renders with text', () => {
    render(<Chip>Tag</Chip>);
    expect(screen.getByText('Tag')).toBeInTheDocument();
  });

  it('renders with custom content', () => {
    render(<Chip>Custom Label</Chip>);
    expect(screen.getByText('Custom Label')).toBeInTheDocument();
  });
});

describe('Tooltip', () => {
  it('renders trigger element', () => {
    render(
      <Tooltip content="Tooltip text">
        <button>Hover me</button>
      </Tooltip>
    );
    const buttons = screen.getAllByRole('button', { name: /hover me/i });
    expect(buttons.length).toBeGreaterThanOrEqual(1);
  });
});

describe('Switch', () => {
  it('renders switch', () => {
    render(<Switch aria-label="Toggle" />);
    expect(screen.getByRole('switch')).toBeInTheDocument();
  });
});
