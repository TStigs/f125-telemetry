import { useId, useMemo } from 'react';
import type { LiveSnapshot, LiveWeatherForecastSample } from '../../../hooks/useLiveTelemetry';
import './WeatherForecastWidget.css';

interface WeatherForecastWidgetProps {
  live: LiveSnapshot | null;
  config: Record<string, unknown>;
}

function weatherGlyph(code: number | undefined, label: string | null | undefined): string {
  if (code === 0) return '☀';
  if (code === 1) return '⛅';
  if (code === 2) return '☁';
  if (code === 3) return '🌦';
  if (code === 4) return '🌧';
  if (code === 5) return '⛈';
  const low = (label || '').toLowerCase();
  if (low.includes('storm')) return '⛈';
  if (low.includes('heavy')) return '🌧';
  if (low.includes('rain')) return '🌦';
  if (low.includes('overcast')) return '☁';
  if (low.includes('cloud')) return '⛅';
  return '☀';
}

function trendArrow(change: string | undefined): { symbol: string; cls: string } {
  if (change === 'up') return { symbol: '↑', cls: 'up' };
  if (change === 'down') return { symbol: '↓', cls: 'down' };
  return { symbol: '→', cls: 'steady' };
}

export function WeatherForecastWidget({ live, config }: WeatherForecastWidgetProps) {
  const gradId = useId();
  const weather = live?.weather ?? null;
  const horizonMin = Number(config.horizonMin ?? 30);

  const forecast = useMemo<LiveWeatherForecastSample[]>(() => {
    const all = weather?.forecast ?? [];
    const within = all.filter((s) => s.time_offset_min <= horizonMin);
    const chosen = within.length >= 2 ? within : all.slice(0, 6);
    return chosen.slice(0, 8);
  }, [weather, horizonMin]);

  const currentLabel = weather?.current ?? live?.session?.weather ?? null;
  const trackTemp = weather?.track_temp_c ?? live?.session?.track_temp_c ?? null;
  const airTemp = weather?.air_temp_c ?? live?.session?.air_temp_c ?? null;
  const currentRain = Math.round(weather?.rain_percentage ?? live?.race?.rain_percentage ?? 0);
  const crossover = weather?.crossover_alert ?? null;

  // Build SVG Rain % Area Curve
  const svgW = 320;
  const svgH = 74;
  const padX = 14;
  const padTop = 10;
  const padBot = 12;
  const plotW = svgW - padX * 2;
  const plotH = svgH - padTop - padBot;

  const chart = useMemo(() => {
    if (forecast.length < 2) return null;
    const minOff = forecast[0].time_offset_min;
    const maxOff = Math.max(minOff + 5, forecast[forecast.length - 1].time_offset_min);

    const pts = forecast.map((s) => {
      const x = padX + ((s.time_offset_min - minOff) / (maxOff - minOff)) * plotW;
      const rain = Math.max(0, Math.min(100, s.rain_percentage));
      const y = padTop + (1 - rain / 100) * plotH;
      return { x, y, sample: s };
    });

    const linePath = pts
      .map((p, idx) => `${idx === 0 ? 'M' : 'L'}${p.x.toFixed(1)},${p.y.toFixed(1)}`)
      .join(' ');
    const baseY = padTop + plotH;
    const areaPath = `${linePath} L${pts[pts.length - 1].x.toFixed(1)},${baseY.toFixed(1)} L${pts[0].x.toFixed(1)},${baseY.toFixed(1)} Z`;

    const y40 = padTop + 0.6 * plotH;
    const y70 = padTop + 0.3 * plotH;

    return { pts, linePath, areaPath, y40, y70, baseY };
  }, [forecast, plotW, plotH]);

  return (
    <div className="pw-card pw-wx-card">
      <div className="pw-card-head">
        <span className="pw-card-label">
          {weatherGlyph(forecast[0]?.weather_code, currentLabel)} WEATHER · {currentLabel ?? 'STANDBY'}
        </span>
        {crossover ? (
          <span className={`pw-pill ${crossover.direction === 'wetting' ? 'amber' : 'green'}`}>
            {crossover.direction === 'wetting' ? '☔ ' : '☀ '}
            {crossover.target_tyre.toUpperCase()} ~{crossover.in_minutes}m ({crossover.rain_percentage}%)
          </span>
        ) : (
          <span className={`pw-pill ${currentRain >= 40 ? 'blue' : 'muted'}`}>
            RAIN {currentRain}%
          </span>
        )}
      </div>

      {/* Live Temps & Accuracy Strip */}
      <div className="pw-wx-metrics">
        <span>
          Track <strong>{trackTemp !== null ? `${Math.round(trackTemp)}°C` : '—'}</strong>
        </span>
        <span>
          Air <strong>{airTemp !== null ? `${Math.round(airTemp)}°C` : '—'}</strong>
        </span>
        {weather?.forecast_accuracy && (
          <span className="pw-wx-acc">{weather.forecast_accuracy}</span>
        )}
      </div>

      {/* Rain Probability Curve SVG (expands automatically when container height allows) */}
      {chart && (
        <div className="pw-wx-chart-wrap">
          <svg
            viewBox={`0 0 ${svgW} ${svgH}`}
            className="pw-wx-svg"
            preserveAspectRatio="none"
            role="img"
            aria-label={`Rain forecast curve over next ${horizonMin} minutes`}
          >
            <defs>
              <linearGradient id={gradId} x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#00b0ff" stopOpacity="0.45" />
                <stop offset="100%" stopColor="#00b0ff" stopOpacity="0.02" />
              </linearGradient>
            </defs>

            {/* Threshold guide lines: 70% Wet, 40% Inter */}
            <line x1={padX} y1={chart.y70} x2={svgW - padX} y2={chart.y70} className="pw-wx-thresh wet" />
            <line x1={padX} y1={chart.y40} x2={svgW - padX} y2={chart.y40} className="pw-wx-thresh inter" />
            <text x={svgW - padX} y={chart.y70 - 2} textAnchor="end" className="pw-wx-thresh-lbl wet">
              WET 70%
            </text>
            <text x={svgW - padX} y={chart.y40 - 2} textAnchor="end" className="pw-wx-thresh-lbl inter">
              INT 40%
            </text>

            {/* Area & Line */}
            <path d={chart.areaPath} fill={`url(#${gradId})`} />
            <path d={chart.linePath} fill="none" stroke="#38bdf8" strokeWidth="2" />

            {/* Sample points */}
            {chart.pts.map((p) => {
              const rain = p.sample.rain_percentage;
              const fill = rain >= 70 ? '#3b82f6' : rain >= 40 ? '#00e100' : '#7dd3fc';
              return (
                <circle
                  key={p.sample.time_offset_min}
                  cx={p.x}
                  cy={p.y}
                  r="3.2"
                  fill={fill}
                  stroke="#0a0a0f"
                  strokeWidth="1.2"
                />
              );
            })}
          </svg>
        </div>
      )}

      {/* Forecast Timeline Chips */}
      {forecast.length > 0 ? (
        <div className="pw-wx-strip">
          {forecast.slice(0, 6).map((s) => {
            const tr = trendArrow(s.track_temp_change);
            const wetCls = s.rain_percentage >= 70 ? 'heavy' : s.rain_percentage >= 40 ? 'inter' : '';
            return (
              <div key={s.time_offset_min} className={`pw-wx-step ${wetCls}`}>
                <span className="pw-wx-off">
                  {s.time_offset_min === 0 ? 'NOW' : `+${s.time_offset_min}m`}
                </span>
                <span className="pw-wx-rain">
                  {weatherGlyph(s.weather_code, s.weather)} <strong>{s.rain_percentage}%</strong>
                </span>
                <span className={`pw-wx-temp ${tr.cls}`}>
                  {s.track_temp_c}°{tr.symbol}
                </span>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="pw-muted-empty">Waiting for session weather forecast…</div>
      )}
    </div>
  );
}
