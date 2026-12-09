import './DemoTourBanner.css';

interface DemoTourBannerProps {
  featuredSessionId: number | null;
  onOpenSelfHost: () => void;
  onDismiss: () => void;
}

export function DemoTourBanner({
  featuredSessionId,
  onOpenSelfHost,
  onDismiss,
}: DemoTourBannerProps) {
  const sid = featuredSessionId;

  return (
    <aside className="demo-tour-bar" aria-label="Interactive demo tour">
      <div className="demo-tour-left">
        <span className="demo-tour-dot" aria-hidden="true" />
        <strong>Live F1 26 Demo</strong>
        <span className="demo-tour-sub">Read-only · zero files saved to your device</span>
      </div>

      <nav className="demo-tour-links" aria-label="Highlighted demo views">
        <a href="#/live">Live Pit Wall</a>
        {sid !== null && (
          <>
            <a href={`#/sessions/${sid}/strategy?view=simulator`}>Strategy Simulator</a>
            <a href={`#/sessions/${sid}/power-fuel?view=boost`}>Boost Optimizer</a>
            <a href={`#/sessions/${sid}/results?view=pace`}>Pace vs. Rivals</a>
            <a href={`#/sessions/${sid}/strategy?view=thermal`}>Tyre Thermal</a>
          </>
        )}
        <button type="button" className="demo-tour-cta" onClick={onOpenSelfHost}>
          Run With Your Console
        </button>
      </nav>

      <button
        type="button"
        className="demo-tour-close"
        onClick={onDismiss}
        aria-label="Dismiss demo tour banner"
      >
        ×
      </button>
    </aside>
  );
}
