import type { LiveSnapshot } from '../../../hooks/useLiveTelemetry';
import './FuelErsWidget.css';

interface FuelErsWidgetProps {
  live: LiveSnapshot | null;
  config: Record<string, unknown>;
}

function formatMj(kj: number | null | undefined): string {
  if (kj === null || kj === undefined) return '—';
  return `${(kj / 1000).toFixed(2)} MJ`;
}

export function FuelErsWidget({ live, config }: FuelErsWidgetProps) {
  const car = live?.car ?? null;
  const showQuotas = config.showQuotas !== false;

  const fuelMargin = car?.fuel_remaining_laps ?? null;
  const fuelStatus =
    fuelMargin === null
      ? { cls: '', call: null }
      : fuelMargin < 0
        ? { cls: 'crit', call: 'LIFT & COAST' }
        : fuelMargin < 0.25
          ? { cls: 'warn', call: 'ON TARGET' }
          : { cls: 'ok', call: 'SURPLUS' };

  const ersPct = Math.max(0, Math.min(100, car?.ers_store_pct ?? 0));
  const ersLitSegments = Math.round(ersPct / 10);
  const ersTone = ersPct <= 15 ? 'crit' : ersPct <= 35 ? 'warn' : 'ok';

  const depKj = car?.ers_deployed_kj ?? null;
  const depLimit = car?.ers_deploy_limit_kj ?? 4000;
  const depPct = depKj !== null && depLimit > 0 ? Math.min(100, (depKj / depLimit) * 100) : 0;

  const hrvKj = car?.ers_harvested_total_kj ?? car?.ers_harvested_mguk_kj ?? null;
  const hrvLimit = car?.ers_harvest_limit_kj ?? 2000;
  const hrvPct = hrvKj !== null && hrvLimit > 0 ? Math.min(100, (hrvKj / hrvLimit) * 100) : 0;

  const netKj = depKj !== null && hrvKj !== null ? Math.round(hrvKj - depKj) : null;

  const deployModePillCls =
    car?.ers_deploy_mode === 3
      ? 'purple'
      : car?.ers_deploy_mode === 2
        ? 'amber'
        : car?.ers_deploy_mode === 0
          ? 'muted'
          : 'blue';

  return (
    <div className="pw-card pw-fe-card">
      <div className="pw-card-head">
        <span className="pw-card-label">FUEL &amp; ERS STRATEGY</span>
        <div className="pw-mini-toggles">
          {car?.ers_deploy_mode_label && (
            <span className={`pw-pill ${deployModePillCls}`}>
              {car.is_2026_regulations && car.ers_deploy_mode === 3
                ? 'BOOST'
                : car.ers_deploy_mode_label.toUpperCase()}
            </span>
          )}
          {car?.is_2026_regulations ? (
            <>
              {car.active_aero_mode && (
                <span className={`pw-pill ${car.active_aero_mode === 'Straight' ? 'green' : 'muted'}`}>
                  {car.active_aero_mode === 'Straight' ? 'AERO STR' : 'AERO CRN'}
                </span>
              )}
              {(car.overtake_available || car.overtake_active) && (
                <span className={`pw-pill ${car.overtake_active ? 'green' : 'amber'}`}>
                  {car.overtake_active ? 'OVTK ON' : 'OVTK RDY'}
                </span>
              )}
            </>
          ) : (
            car?.drs_activation_distance_m ? (
              <span className="pw-pill amber">DRS {car.drs_activation_distance_m}m</span>
            ) : null
          )}
        </div>
      </div>

      {/* Dual Primary Readout: Fuel Margin + ERS Battery */}
      <div className="pw-fe-hero-grid">
        <div className={`pw-fe-panel ${fuelStatus.cls}`}>
          <div className="pw-fe-panel-top">
            <span className="pw-micro-label">FUEL MARGIN</span>
            {fuelStatus.call && (
              <span className={`pw-fe-call ${fuelStatus.cls}`}>{fuelStatus.call}</span>
            )}
          </div>
          <strong className="pw-fe-big">
            {fuelMargin !== null ? `${fuelMargin >= 0 ? '+' : ''}${fuelMargin.toFixed(2)}L` : '—'}
          </strong>
          <div className="pw-fe-sub">
            <span>
              {car?.fuel_remaining_kg !== null && car?.fuel_remaining_kg !== undefined
                ? `${car.fuel_remaining_kg.toFixed(1)} kg`
                : '—'}
              {car?.fuel_burn_kg_per_lap ? ` · ${car.fuel_burn_kg_per_lap.toFixed(2)}/L` : ''}
            </span>
            {car?.fuel_mix_label && <span className="pw-fe-mix">{car.fuel_mix_label}</span>}
          </div>
        </div>

        <div className={`pw-fe-panel ${ersTone}`}>
          <div className="pw-fe-panel-top">
            <span className="pw-micro-label">ERS BATTERY</span>
            {netKj !== null && (
              <span className={`pw-fe-net ${netKj >= 0 ? 'pos' : 'neg'}`}>
                {netKj >= 0 ? '+' : ''}
                {(netKj / 1000).toFixed(2)} MJ
              </span>
            )}
          </div>
          <strong className="pw-fe-big">
            {car?.ers_store_pct !== null && car?.ers_store_pct !== undefined
              ? `${ersPct.toFixed(1)}%`
              : '—'}
          </strong>
          <div className="pw-fe-segments" aria-label={`ERS battery ${ersPct.toFixed(0)}%`}>
            {Array.from({ length: 10 }, (_, i) => (
              <span
                key={i}
                className={`pw-fe-seg ${i < ersLitSegments ? `lit ${ersTone}` : ''}`}
              />
            ))}
          </div>
          <div className="pw-fe-sub">
            <span>{car?.fuel_laps_in_tank ? `Tank ~${car.fuel_laps_in_tank.toFixed(1)}L` : '4.0 MJ Cap'}</span>
            {car?.front_brake_bias && <span>BB {car.front_brake_bias}%</span>}
          </div>
        </div>
      </div>

      {/* Per-Lap Deploy & Harvest Quota Gauges */}
      {showQuotas && (
        <div className="pw-fe-quotas">
          <div className="pw-fe-quota">
            <span className="pw-fe-q-lbl">DEPLOY</span>
            <div className="pw-bar-track">
              <div className="pw-bar-fill amber" style={{ width: `${depPct}%` }} />
            </div>
            <span className="pw-fe-q-val">
              {depKj !== null ? `${formatMj(depKj)} / ${(depLimit / 1000).toFixed(1)}` : '—'}
            </span>
          </div>
          <div className="pw-fe-quota">
            <span className="pw-fe-q-lbl">HARVEST</span>
            <div className="pw-bar-track">
              <div className="pw-bar-fill green" style={{ width: `${hrvPct}%` }} />
            </div>
            <span className="pw-fe-q-val">
              {hrvKj !== null ? `${formatMj(hrvKj)} / ${(hrvLimit / 1000).toFixed(1)}` : '—'}
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
