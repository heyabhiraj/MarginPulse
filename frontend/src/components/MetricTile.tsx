"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

import { Icon, type IconName } from "./Icon";

const FLASH_MS = 600;

/**
 * True for 600 ms after `value` changes (not on first render) — the "changed value" highlight (UX spec §10).
 * The `.flash` animation is switched off under `prefers-reduced-motion`.
 */
export function useFlashOnChange(value: unknown): boolean {
  const previous = useRef(value);
  const [flash, setFlash] = useState(false);
  useEffect(() => {
    if (Object.is(previous.current, value)) return;
    previous.current = value;
    setFlash(true);
    const timer = setTimeout(() => setFlash(false), FLASH_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return flash;
}

type MetricTileProps = {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  icon?: IconName;
  /** `crit` tints the icon badge (e.g. Below floor > 0). State is still carried by the text. */
  tone?: "crit";
  loading?: boolean;
};

export function MetricTile({ label, value, sub, icon, tone, loading }: MetricTileProps) {
  const flash = useFlashOnChange(typeof value === "string" || typeof value === "number" ? value : undefined);
  if (loading) {
    return (
      <div className="card tile" aria-busy="true">
        <span className="sr-only">{label}: loading</span>
        <span className="sk" style={{ width: "40%", height: 14 }} aria-hidden="true" />
        <span className="sk" style={{ width: "70%", height: 32, marginTop: 12 }} aria-hidden="true" />
        <span className="sk" style={{ width: "50%", height: 12, marginTop: 8 }} aria-hidden="true" />
      </div>
    );
  }
  return (
    <div className="card tile">
      <div className="tile-label">
        {label}
        {icon ? (
          <span className={`tile-ic${tone === "crit" ? " crit" : ""}`}>
            <Icon name={icon} />
          </span>
        ) : null}
      </div>
      <p className={`tile-value${flash ? " flash" : ""}`}>{value}</p>
      {sub ? <p className="tile-sub">{sub}</p> : null}
    </div>
  );
}
