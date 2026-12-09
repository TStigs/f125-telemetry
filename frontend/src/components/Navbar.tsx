import { useEffect, useRef, useState } from 'react';
import type { AppRoute } from '../router';
import './Navbar.css';

interface NavbarProps {
  route: AppRoute;
  health: 'online' | 'error' | 'disconnected';
  listenerActive: boolean;
  demoMode?: boolean;
  broadcastActive?: boolean;
  udpPort: number;
  currentTrack: string;
  onOpenConnectionSettings: () => void;
}

interface NavItem {
  id: 'sessions' | 'tracks' | 'live' | 'seasons';
  label: string;
  href: string;
}

const NAV_ITEMS: NavItem[] = [
  { id: 'sessions', label: 'Sessions', href: '#/sessions' },
  { id: 'tracks', label: 'Tracks', href: '#/tracks' },
  { id: 'live', label: 'Live Pit Wall', href: '#/live' },
  { id: 'seasons', label: 'Seasons', href: '#/seasons' },
];

export function Navbar({
  route,
  health,
  listenerActive,
  demoMode = false,
  broadcastActive = false,
  udpPort,
  currentTrack,
  onOpenConnectionSettings,
}: NavbarProps) {
  const headerInnerRef = useRef<HTMLDivElement | null>(null);
  const menuListRef = useRef<HTMLUListElement | null>(null);
  const [isWide, setIsWide] = useState<boolean>(true);

  const activeNavId: NavItem['id'] =
    route.page === 'session-detail'
      ? 'sessions'
      : route.page === 'track-detail'
        ? 'tracks'
        : route.page;

  // Measure whether the full inline nav fits without horizontal overflow.
  useEffect(() => {
    const headerInner = headerInnerRef.current;
    const menuEl = menuListRef.current;
    if (!headerInner || !menuEl) return;

    const updateLayout = () => {
      // Narrow breakpoint threshold keeps header clean before controls crowd.
      const wideEnough = headerInner.clientWidth >= 780;
      setIsWide(wideEnough);
      if (wideEnough) {
        if (menuEl.hasAttribute('popover')) {
          try {
            if (menuEl.matches(':popover-open')) {
              menuEl.hidePopover();
            }
          } catch {
            // Browser without popover support
          }
          menuEl.removeAttribute('popover');
        }
      } else if (!menuEl.hasAttribute('popover')) {
        menuEl.setAttribute('popover', 'auto');
      }
    };

    updateLayout();
    const ro = new ResizeObserver(updateLayout);
    ro.observe(headerInner);
    return () => ro.disconnect();
  }, []);

  const handleNavClick = () => {
    const menuEl = menuListRef.current;
    if (!menuEl || isWide) return;
    try {
      if (menuEl.matches(':popover-open')) {
        menuEl.hidePopover();
      }
    } catch {
      // Ignore if popover API unavailable
    }
  };

  const feedActive = demoMode ? broadcastActive : listenerActive;
  const hasLiveTrack =
    !demoMode &&
    listenerActive &&
    currentTrack &&
    currentTrack !== 'Waiting for UDP...' &&
    currentTrack !== 'Unknown Track';

  return (
    <header className={`site-header ${isWide ? 'is-wide' : 'is-narrow'}`}>
      <div className="site-header-inner" ref={headerInnerRef}>
        <a href={demoMode ? '#/live' : '#/sessions'} className="site-brand">
          <span className="brand-badge">F1</span>
          <span className="brand-title">Telemetry Hub</span>
        </a>

        <nav aria-label="Primary" className="site-nav">
          <button
            type="button"
            className="nav-menu-toggle"
            popoverTarget="primary-nav-menu"
            popoverTargetAction="toggle"
            aria-controls="primary-nav-menu"
            aria-label="Toggle navigation menu"
          >
            <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
              <path
                d="M3 5.5h14M3 10h14M3 14.5h14"
                stroke="currentColor"
                strokeWidth="1.75"
                strokeLinecap="round"
              />
            </svg>
            <span>Menu</span>
          </button>

          <ul id="primary-nav-menu" ref={menuListRef} className="site-nav-list">
            {NAV_ITEMS.map((item) => {
              const isCurrent = activeNavId === item.id;
              return (
                <li key={item.id}>
                  <a
                    href={item.href}
                    className="site-nav-link"
                    aria-current={isCurrent ? 'page' : undefined}
                    onClick={handleNavClick}
                  >
                    {item.id === 'live' && (
                      <span
                        className={`nav-live-dot ${feedActive ? 'active' : ''}`}
                        aria-hidden="true"
                      />
                    )}
                    <span>{item.label}</span>
                  </a>
                </li>
              );
            })}
          </ul>
        </nav>

        <div className="site-header-status">
          {hasLiveTrack && route.page !== 'live' && (
            <a href="#/live" className="header-live-pill">
              <span className="header-live-dot" aria-hidden="true" />
              <span>Live: {currentTrack}</span>
            </a>
          )}
          <button
            type="button"
            className={`header-udp-btn ${feedActive ? 'active' : ''}`}
            onClick={onOpenConnectionSettings}
            disabled={health !== 'online'}
            title={
              demoMode
                ? 'Read-only live demo — view privacy info and Docker self-host instructions'
                : `UDP :${udpPort} — Configure Bind IP, port, sender filter, and in-game telemetry setup`
            }
          >
            <span className={`header-udp-dot ${feedActive ? 'active' : ''}`} aria-hidden="true" />
            <span>{demoMode ? 'Demo & Self-Host' : 'Connection Settings'}</span>
          </button>
          <div className="status-indicator" title={`Backend API: ${health}`}>
            <span className={`status-dot ${health}`} aria-hidden="true" />
            <span className="status-text">
              {health === 'online' ? 'Connected' : health === 'error' ? 'API Error' : 'Offline'}
            </span>
          </div>
        </div>
      </div>
    </header>
  );
}
