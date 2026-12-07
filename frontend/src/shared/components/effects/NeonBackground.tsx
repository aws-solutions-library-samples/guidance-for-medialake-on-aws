import type { CSSProperties } from 'react';
import { useMemo } from 'react';
import { useColorMode } from '@/stores/themeStore';

/**
 * Toned-down neon backdrop: a dark atmospheric base with a faint grid and
 * three large, slow accent washes. The previous treatment (high-opacity
 * magenta/green grid, six pulsing orbs, four electric sweep lines) was
 * retired — neon energy now lives in accents, not ambient chaos.
 */

// Three large, slow drift washes — stable positions, generated once.
function generateOrbStyles() {
  return [...Array(3)].map((_, i) => ({
    width: Math.random() * 160 + 220,
    height: Math.random() * 160 + 220,
    left: Math.random() * 100,
    top: Math.random() * 100,
    animationDuration: 24 + i * 6,
    animationDelay: i * 3,
  }));
}

const staticOrbStyles = generateOrbStyles();

// Faint neutral grid — structure, not spectacle.
const gridStyle: CSSProperties = {
  backgroundImage: `
    linear-gradient(rgba(148, 163, 184, 0.10) 1px, transparent 1px),
    linear-gradient(90deg, rgba(148, 163, 184, 0.10) 1px, transparent 1px)
  `,
  backgroundSize: '56px 56px',
  animation: 'neon-grid 40s linear infinite',
};

export function NeonBackground() {
  const mode = useColorMode();

  const orbStyles = useMemo(() => staticOrbStyles, []);

  return (
    <div className="fixed inset-0 overflow-hidden pointer-events-none">
      {/* Atmospheric tint over the near-black base */}
      <div
        className="absolute inset-0"
        style={{
          background:
            mode === 'dark'
              ? 'radial-gradient(ellipse at 20% 0%, rgba(244, 63, 142, 0.08), transparent 55%), radial-gradient(ellipse at 80% 100%, rgba(34, 211, 238, 0.07), transparent 55%)'
              : 'radial-gradient(ellipse at 20% 0%, rgba(214, 0, 108, 0.05), transparent 55%), radial-gradient(ellipse at 80% 100%, rgba(0, 115, 214, 0.05), transparent 55%)',
        }}
      />

      {/* Faint grid */}
      <div
        className={`absolute inset-0 ${mode === 'dark' ? 'opacity-40' : 'opacity-25'}`}
        style={gridStyle}
      />

      {/* Slow accent washes — heavily blurred, low opacity */}
      <div className="absolute inset-0">
        {orbStyles.map((orb, i) => (
          <div
            key={i}
            className={`absolute rounded-full ${
              mode === 'dark' ? 'opacity-[0.10]' : 'opacity-[0.07]'
            } ${i % 2 === 0 ? 'bg-pink-500' : 'bg-cyan-500'}`}
            style={{
              width: `${orb.width}px`,
              height: `${orb.height}px`,
              left: `${orb.left}%`,
              top: `${orb.top}%`,
              filter: 'blur(80px)',
              animation: `neon-float-${i + 1} ${orb.animationDuration}s ease-in-out infinite`,
              animationDelay: `${orb.animationDelay}s`,
            }}
          />
        ))}
      </div>
    </div>
  );
}
