import type { CSSProperties } from 'react';
import { useColorMode } from '@/stores/themeStore';
import { useMemo } from 'react';

// Generate particle data once and reuse
const generateParticleData = () => {
  const particles = [];
  for (let i = 0; i < 8; i++) {
    particles.push({
      id: i,
      width: Math.random() * 100 + 50,
      height: Math.random() * 100 + 50,
      left: Math.random() * 100,
      top: Math.random() * 100,
      animationDuration: 20 + i * 3,
      animationDelay: i * 2,
      driftType: (i % 3) + 1,
    });
  }
  return particles;
};

// Static style objects hoisted to module scope to avoid re-creation on every render
const wave1StaticStyle: CSSProperties = {
  animation: 'waves-motion 15s linear infinite',
  clipPath: 'polygon(0 40%, 100% 30%, 100% 70%, 0 60%)',
};

const wave2StaticStyle: CSSProperties = {
  animation: 'waves-motion 20s linear infinite reverse',
  clipPath: 'polygon(0 60%, 100% 50%, 100% 90%, 0 80%)',
};

const wave3StaticStyle: CSSProperties = {
  animation: 'waves-motion 25s linear infinite',
  clipPath: 'polygon(0 20%, 100% 10%, 100% 50%, 0 40%)',
};

const sphere1StaticStyle: CSSProperties = {
  left: '-10%',
  top: '-10%',
  filter: 'blur(80px)',
  animation: 'waves-sphere-float 20s ease-in-out infinite',
};

const sphere2StaticStyle: CSSProperties = {
  right: '-10%',
  bottom: '-10%',
  filter: 'blur(80px)',
  animation: 'waves-sphere-float 25s ease-in-out infinite reverse',
};

const sphere3StaticStyle: CSSProperties = {
  left: '50%',
  top: '50%',
  transform: 'translate(-50%, -50%)',
  filter: 'blur(80px)',
  animation: 'waves-sphere-pulse 15s ease-in-out infinite',
};

export function WavesBackground() {
  const mode = useColorMode();
  const particleData = useMemo(() => generateParticleData(), []);

  return (
    <div className="fixed inset-0 overflow-hidden pointer-events-none">
      {/* Base Gradient Background */}
      <div
        className="absolute inset-0 transition-all duration-1000"
        style={{
          background:
            mode === 'dark'
              ? 'linear-gradient(125deg, #1a1b26 0%, #24283b 100%)'
              : 'linear-gradient(125deg, #f8fafc 0%, #e2e8f0 100%)',
        }}
      />

      {/* Wave Layers */}
      <div className="absolute inset-0 overflow-hidden">
        {/* Wave 1 */}
        <div
          className="absolute w-[200%] h-full opacity-40"
          style={{
            ...wave1StaticStyle,
            background:
              mode === 'dark'
                ? 'linear-gradient(90deg, #3b82f6, #8b5cf6, #ec4899, #3b82f6)'
                : 'linear-gradient(90deg, #60a5fa, #a78bfa, #f472b6, #60a5fa)',
          }}
        />

        {/* Wave 2 */}
        <div
          className="absolute w-[200%] h-full opacity-30"
          style={{
            ...wave2StaticStyle,
            background:
              mode === 'dark'
                ? 'linear-gradient(90deg, #10b981, #3b82f6, #8b5cf6, #10b981)'
                : 'linear-gradient(90deg, #34d399, #60a5fa, #a78bfa, #34d399)',
          }}
        />

        {/* Wave 3 */}
        <div
          className="absolute w-[200%] h-full opacity-25"
          style={{
            ...wave3StaticStyle,
            background:
              mode === 'dark'
                ? 'linear-gradient(90deg, #f59e0b, #ef4444, #ec4899, #f59e0b)'
                : 'linear-gradient(90deg, #fbbf24, #f87171, #f472b6, #fbbf24)',
          }}
        />
      </div>

      {/* Ambient Spheres */}
      <div className="absolute inset-0">
        {/* Sphere 1 */}
        <div
          className="absolute w-[500px] h-[500px] rounded-full"
          style={{
            ...sphere1StaticStyle,
            background:
              mode === 'dark'
                ? 'radial-gradient(circle, rgba(59, 130, 246, 0.4) 0%, transparent 70%)'
                : 'radial-gradient(circle, rgba(96, 165, 250, 0.3) 0%, transparent 70%)',
          }}
        />

        {/* Sphere 2 */}
        <div
          className="absolute w-[400px] h-[400px] rounded-full"
          style={{
            ...sphere2StaticStyle,
            background:
              mode === 'dark'
                ? 'radial-gradient(circle, rgba(139, 92, 246, 0.4) 0%, transparent 70%)'
                : 'radial-gradient(circle, rgba(167, 139, 250, 0.3) 0%, transparent 70%)',
          }}
        />

        {/* Sphere 3 */}
        <div
          className="absolute w-[350px] h-[350px] rounded-full"
          style={{
            ...sphere3StaticStyle,
            background:
              mode === 'dark'
                ? 'radial-gradient(circle, rgba(236, 72, 153, 0.3) 0%, transparent 70%)'
                : 'radial-gradient(circle, rgba(244, 114, 182, 0.25) 0%, transparent 70%)',
          }}
        />

        {/* Additional floating particles */}
        {particleData.map((particle) => (
          <div
            key={particle.id}
            className="absolute rounded-full"
            style={{
              width: `${particle.width}px`,
              height: `${particle.height}px`,
              background:
                mode === 'dark'
                  ? `radial-gradient(circle, rgba(100, 150, 255, 0.2) 0%, transparent 70%)`
                  : `radial-gradient(circle, rgba(150, 180, 255, 0.15) 0%, transparent 70%)`,
              left: `${particle.left}%`,
              top: `${particle.top}%`,
              filter: 'blur(40px)',
              animation: `waves-sphere-drift-${particle.driftType} ${particle.animationDuration}s ease-in-out infinite`,
              animationDelay: `${particle.animationDelay}s`,
            }}
          />
        ))}
      </div>
    </div>
  );
}
