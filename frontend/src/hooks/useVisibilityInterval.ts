import { useEffect, useRef } from 'react';

/**
 * Runs a polling callback on a fixed interval only while the page tab is visible,
 * and triggers an immediate refresh when the user returns to the tab.
 */
export function useVisibilityInterval(callback: () => void, intervalMs: number): void {
  const cbRef = useRef(callback);
  cbRef.current = callback;

  useEffect(() => {
    const tick = () => {
      if (document.visibilityState === 'visible') {
        cbRef.current();
      }
    };

    const timer = setInterval(tick, intervalMs);
    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        cbRef.current();
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [intervalMs]);
}
