import { Orb } from '@/types';

const orbs: Orb[] = [
  {
    id: 1,
    size: 400,
    color: '#10b981',
    left: '10%',
    top: '20%',
    duration: '22s',
    delay: '0s',
    opacity: 0.4,
  },
  {
    id: 2,
    size: 350,
    color: '#3b82f6',
    left: '70%',
    top: '60%',
    duration: '27s',
    delay: '2s',
    opacity: 0.4,
  },
  {
    id: 3,
    size: 450,
    color: '#8b5cf6',
    left: '40%',
    top: '40%',
    duration: '32s',
    delay: '4s',
    opacity: 0.35,
  },
  {
    id: 4,
    size: 380,
    color: '#ec4899',
    left: '80%',
    top: '20%',
    duration: '37s',
    delay: '6s',
    opacity: 0.35,
  },
  {
    id: 5,
    size: 420,
    color: '#f59e0b',
    left: '20%',
    top: '70%',
    duration: '42s',
    delay: '8s',
    opacity: 0.35,
  },
];

const lightThemeColors = {
  1: '#86efac',
  2: '#93c5fd',
  3: '#c4b5fd',
  4: '#fbcfe8',
  5: '#fcd34d',
};

const lightThemeOpacity = {
  1: 0.25,
  2: 0.25,
  3: 0.2,
  4: 0.2,
  5: 0.2,
};

export function FloatingOrbs() {
  return (
    <div className="absolute inset-0 overflow-hidden pointer-events-none">
      {orbs.map((orb) => (
        <div key={orb.id}>
          {/* Dark theme orb — no `light:` variant exists; hide by default,
              reveal via dark: (previously visible in light mode too) */}
          <div
            className="absolute rounded-full blur-[70px] animate-float-orb hidden dark:block"
            style={{
              width: `${orb.size}px`,
              height: `${orb.size}px`,
              left: orb.left,
              top: orb.top,
              background: `radial-gradient(circle, ${orb.color} 0%, transparent 70%)`,
              opacity: orb.opacity,
              animationDuration: orb.duration,
              animationDelay: orb.delay,
            }}
          />

          {/* Light theme orb — base visible, hidden in dark */}
          <div
            className="absolute rounded-full blur-[70px] animate-float-orb dark:hidden"
            style={{
              width: `${orb.size}px`,
              height: `${orb.size}px`,
              left: orb.left,
              top: orb.top,
              background: `radial-gradient(circle, ${lightThemeColors[orb.id as keyof typeof lightThemeColors]} 0%, transparent 70%)`,
              opacity: lightThemeOpacity[orb.id as keyof typeof lightThemeOpacity],
              animationDuration: orb.duration,
              animationDelay: orb.delay,
            }}
          />
        </div>
      ))}
    </div>
  );
}
