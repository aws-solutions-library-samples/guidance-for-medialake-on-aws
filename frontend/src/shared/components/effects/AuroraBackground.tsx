export function AuroraBackground() {
  return (
    <div className="absolute inset-0 z-0 opacity-50 overflow-hidden">
      {/* Aurora Base — dark theme. Only a `dark` custom variant exists (no
          `light:` variant is defined), so light-mode styling is the BASE and
          dark: overrides — previously the dark base also rendered in light
          mode and the light layers never rendered at all. */}
      <div
        className="absolute inset-0 opacity-80 animate-aurora-shift hidden dark:block"
        style={{
          background: `
            radial-gradient(ellipse at top, rgb(30 58 138) 0%, transparent 55%),
            radial-gradient(ellipse at bottom, rgb(6 78 59) 0%, transparent 55%)
          `,
        }}
      />

      {/* Light theme aurora base */}
      <div
        className="absolute inset-0 opacity-60 animate-aurora-shift dark:hidden"
        style={{
          background: `
            radial-gradient(ellipse at top, rgb(219 234 254) 0%, transparent 55%),
            radial-gradient(ellipse at bottom, rgb(209 250 229) 0%, transparent 55%)
          `,
        }}
      />

      {/* Aurora Gradient - Dark theme */}
      <div
        className="absolute inset-0 opacity-25 blur-[110px] animate-rotate-gradient hidden dark:block"
        style={{
          background:
            'linear-gradient(135deg, #667eea 0%, #764ba2 25%, #f093fb 50%, #c471f5 75%, #667eea 100%)',
        }}
      />

      {/* Aurora Gradient - Light theme */}
      <div
        className="absolute inset-0 opacity-20 blur-[110px] animate-rotate-gradient dark:hidden"
        style={{
          background:
            'linear-gradient(135deg, #a78bfa 0%, #c084fc 25%, #f0abfc 50%, #e879f9 75%, #a78bfa 100%)',
        }}
      />
    </div>
  );
}
