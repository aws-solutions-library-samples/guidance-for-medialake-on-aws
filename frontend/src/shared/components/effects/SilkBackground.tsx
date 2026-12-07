import type { CSSProperties } from 'react';
import { useColorMode } from '@/stores/themeStore';
import { useMemo } from 'react';

// Generate particle data once and reuse
const generateSilkParticles = () => {
  const particles = [];
  for (let i = 0; i < 6; i++) {
    particles.push({
      id: i,
      width: Math.random() * 80 + 40,
      height: Math.random() * 80 + 40,
      left: Math.random() * 100,
      top: Math.random() * 100,
      animationDuration: 15 + i * 3,
      animationDelay: i * 2,
    });
  }
  return particles;
};

// Static style objects hoisted to module scope to avoid re-creation on every render
const ribbon1StaticStyle: CSSProperties = {
  top: '10%',
  left: '-25%',
  transform: 'rotate(-5deg)',
  filter: 'blur(60px)',
  animation: 'silk-ribbon-flow-1 20s ease-in-out infinite',
};

const ribbon2StaticStyle: CSSProperties = {
  top: '30%',
  left: '-25%',
  transform: 'rotate(3deg)',
  filter: 'blur(60px)',
  animation: 'silk-ribbon-flow-2 25s ease-in-out infinite reverse',
};

const ribbon3StaticStyle: CSSProperties = {
  top: '50%',
  left: '-25%',
  transform: 'rotate(-2deg)',
  filter: 'blur(60px)',
  animation: 'silk-ribbon-flow-3 30s ease-in-out infinite',
};

const node1StaticStyle: CSSProperties = {
  left: '20%',
  top: '30%',
  filter: 'blur(40px)',
  animation: 'silk-node-pulse-1 8s ease-in-out infinite',
};

const node2StaticStyle: CSSProperties = {
  right: '25%',
  top: '50%',
  filter: 'blur(40px)',
  animation: 'silk-node-pulse-2 10s ease-in-out infinite',
  animationDelay: '2s',
};

const node3StaticStyle: CSSProperties = {
  left: '60%',
  bottom: '20%',
  filter: 'blur(40px)',
  animation: 'silk-node-pulse-3 12s ease-in-out infinite',
  animationDelay: '4s',
};

const meshOverlayStaticStyle: CSSProperties = {
  backgroundSize: '50px 50px',
};

export function SilkBackground() {
  const mode = useColorMode();
  const silkParticles = useMemo(() => generateSilkParticles(), []);

  return (
    <div className="fixed inset-0 overflow-hidden pointer-events-none">
      {/* Radial Gradient Base */}
      <div
        className={`absolute inset-0 transition-all duration-1000 ${
          mode === 'dark'
            ? 'bg-gradient-radial from-indigo-950 via-slate-900 to-black'
            : 'bg-gradient-radial from-sky-50 via-blue-50 to-cyan-100'
        }`}
        style={{
          background:
            mode === 'dark'
              ? 'radial-gradient(ellipse at top, #0f0f23 0%, #000000 100%)'
              : 'radial-gradient(ellipse at top, #f0f9ff 0%, #e0f2fe 100%)',
        }}
      />

      {/* Silk Aurora Ribbons */}
      <div className="absolute inset-0">
        {/* Ribbon 1 - Purple */}
        <div
          className="absolute w-[150%] h-[40%] opacity-40"
          style={{
            ...ribbon1StaticStyle,
            background:
              mode === 'dark'
                ? 'linear-gradient(90deg, transparent, #4c1d95, #7c3aed, #a78bfa, transparent)'
                : 'linear-gradient(90deg, transparent, #7c3aed, #a78bfa, #c4b5fd, transparent)',
            opacity: mode === 'dark' ? 0.4 : 0.3,
          }}
        />

        {/* Ribbon 2 - Blue */}
        <div
          className="absolute w-[150%] h-[40%] opacity-40"
          style={{
            ...ribbon2StaticStyle,
            background:
              mode === 'dark'
                ? 'linear-gradient(90deg, transparent, #1e3a8a, #2563eb, #60a5fa, transparent)'
                : 'linear-gradient(90deg, transparent, #2563eb, #60a5fa, #93c5fd, transparent)',
            opacity: mode === 'dark' ? 0.4 : 0.3,
          }}
        />

        {/* Ribbon 3 - Pink */}
        <div
          className="absolute w-[150%] h-[40%] opacity-40"
          style={{
            ...ribbon3StaticStyle,
            background:
              mode === 'dark'
                ? 'linear-gradient(90deg, transparent, #831843, #be185d, #f472b6, transparent)'
                : 'linear-gradient(90deg, transparent, #db2777, #f472b6, #fbcfe8, transparent)',
            opacity: mode === 'dark' ? 0.4 : 0.25,
          }}
        />
      </div>

      {/* Glowing Nodes */}
      <div className="absolute inset-0">
        {/* Node 1 - Purple */}
        <div
          className="absolute w-[120px] h-[120px] rounded-full"
          style={{
            ...node1StaticStyle,
            background:
              mode === 'dark'
                ? 'radial-gradient(circle, rgba(168, 85, 247, 0.4) 0%, transparent 70%)'
                : 'radial-gradient(circle, rgba(124, 58, 237, 0.3) 0%, transparent 70%)',
          }}
        />

        {/* Node 2 - Blue */}
        <div
          className="absolute w-[120px] h-[120px] rounded-full"
          style={{
            ...node2StaticStyle,
            background:
              mode === 'dark'
                ? 'radial-gradient(circle, rgba(59, 130, 246, 0.4) 0%, transparent 70%)'
                : 'radial-gradient(circle, rgba(37, 99, 235, 0.3) 0%, transparent 70%)',
          }}
        />

        {/* Node 3 - Pink */}
        <div
          className="absolute w-[120px] h-[120px] rounded-full"
          style={{
            ...node3StaticStyle,
            background:
              mode === 'dark'
                ? 'radial-gradient(circle, rgba(236, 72, 153, 0.4) 0%, transparent 70%)'
                : 'radial-gradient(circle, rgba(219, 39, 119, 0.3) 0%, transparent 70%)',
          }}
        />

        {/* Additional smaller nodes for depth */}
        {silkParticles.map((particle) => (
          <div
            key={particle.id}
            className="absolute rounded-full"
            style={{
              width: `${particle.width}px`,
              height: `${particle.height}px`,
              background:
                mode === 'dark'
                  ? `radial-gradient(circle, rgba(150, 120, 255, 0.2) 0%, transparent 70%)`
                  : `radial-gradient(circle, rgba(120, 100, 255, 0.15) 0%, transparent 70%)`,
              left: `${particle.left}%`,
              top: `${particle.top}%`,
              filter: 'blur(30px)',
              animation: `silk-node-drift ${particle.animationDuration}s ease-in-out infinite`,
              animationDelay: `${particle.animationDelay}s`,
            }}
          />
        ))}
      </div>

      {/* Subtle Mesh Overlay */}
      <div
        className="absolute inset-0 opacity-20"
        style={{
          ...meshOverlayStaticStyle,
          backgroundImage:
            mode === 'dark'
              ? 'linear-gradient(rgba(255, 255, 255, 0.01) 1px, transparent 1px), linear-gradient(90deg, rgba(255, 255, 255, 0.01) 1px, transparent 1px)'
              : 'linear-gradient(rgba(0, 0, 0, 0.02) 1px, transparent 1px), linear-gradient(90deg, rgba(0, 0, 0, 0.02) 1px, transparent 1px)',
        }}
      />
    </div>
  );
}
